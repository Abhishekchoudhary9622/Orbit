"""ORBIT verified task execution engine with autonomous discovery, follow-up context, TTS, audit, and recovery."""
from __future__ import annotations

import asyncio
import time
import uuid
from typing import Any, Callable

from app.audio.tts import LocalTTS
from app.audio.wake_engine import ConversationState
from app.automation.browser import BrowserController
from app.automation.windows_desktop import (
    click_ui_element,
    fetch_url_text,
    find_files,
    focus_window,
    get_active_window_info,
    list_open_windows,
    open_known_folder,
    open_url,
    open_user_file,
)
from app.config import settings
from app.core.state import RuntimeState
from app.discovery.registry import DiscoveryRegistry, activate_hwnd, adjust_system_volume, close_hwnd, set_window_state
from app.execution.runner import ALLOWED_HOTKEYS, ALLOWED_PRESS_KEYS, ActionExecutor
from app.inference.model_client import ModelClient, classify_model_error
from app.memory.preferences import PreferencesStore
from app.perception.screen import capture_once
from app.providers.manager import AIProviderManager
from app.providers.tinyfish import TinyFishClient
from app.routing.router import RouteDecision, route_command
from app.safety.policy import classify_action_risk
from app.security.audit import AuditLogger


class TaskEngine:
    def __init__(
        self,
        state: RuntimeState,
        executor: ActionExecutor,
        get_model: Callable[[], ModelClient | None],
        discovery: DiscoveryRegistry,
        preferences: PreferencesStore,
        audit: AuditLogger,
        tinyfish: TinyFishClient | None = None,
        tts: LocalTTS | None = None,
        provider_manager: AIProviderManager | None = None,
    ) -> None:
        self.state = state
        self.executor = executor
        self.get_model = get_model
        self.discovery = discovery
        self.preferences = preferences
        self.audit = audit
        self.tinyfish = tinyfish
        self.tts = tts
        self.provider_manager = provider_manager
        self.browser = BrowserController()
        self._active_task: asyncio.Task[None] | None = None
        self._cancel_event: asyncio.Event | None = None
        # Conversation follow-up context (no secrets, no screenshots!)
        self.context: dict[str, Any] = {}

    def is_running(self) -> bool:
        return self._active_task is not None and not self._active_task.done()

    async def cancel_current(self) -> bool:
        if not self.is_running() or self._cancel_event is None:
            return False
        self._cancel_event.set()
        if self._active_task is not None:
            self._active_task.cancel()
        if self.tts:
            self.tts.stop()
        self.audit.record("task_cancelled", "Active task cancelled by user", risk="low", outcome="cancelled")
        await self.state.log("Active task cancelled", level="warning", component="tasks")
        return True

    async def start_task(self, instruction: str, source: str = "text") -> dict[str, Any]:
        cleaned = " ".join((instruction or "").strip().split())
        if len(cleaned) < 2:
            raise ValueError("Task instruction is too short")

        t_route = time.perf_counter()
        prefs = self.preferences.get()
        route = route_command(cleaned, context=self.context, app_aliases=prefs.get("app_aliases"))
        intent_ms = (time.perf_counter() - t_route) * 1000.0
        await self.state.record_metric("intent_processing_ms", intent_ms)

        # Handle immediate voice/text interruption cleanly.
        if route.category == "control" and route.intent == "cancel":
            cancelled = await self.cancel_current()
            if self.tts:
                self.tts.speak_async("Cancelled." if cancelled else "Nothing is running.")
            return {
                "task_id": "cancel",
                "instruction": cleaned,
                "goal": cleaned,
                "intent": "cancel",
                "route_category": "control",
                "requires_llm": False,
                "summary": "Cancelled active task." if cancelled else "No active task to cancel.",
                "status": "cancelled",
                "steps": [],
                "started_at": time.time(),
                "finished_at": time.time(),
                "duration_ms": round(intent_ms, 1),
            }

        # Prevent ambient background conversation (without wake word) from burning cloud AI quota!
        if source == "voice" and route.requires_llm and not self.state.wake_word_enabled:
            if route.category not in {"screen_understanding", "browser_automation"}:
                await self.state.log(
                    f"Ignored non-command ambient speech (avoided cloud AI call): {cleaned[:80]}",
                    component="audio",
                )
                return {
                    "task_id": "ignored",
                    "instruction": cleaned,
                    "goal": cleaned,
                    "intent": "ambient_ignored",
                    "route_category": route.category,
                    "requires_llm": False,
                    "summary": "Ignored ambient speech (enable wake word or type to send general prompts to AI).",
                    "status": "cancelled",
                    "steps": [],
                    "started_at": time.time(),
                    "finished_at": time.time(),
                    "duration_ms": round(intent_ms, 1),
                }

        # Strict offline-first guard: never invoke cloud AI when Offline Mode is enabled!
        if route.requires_llm and self.state.offline_mode:
            msg = "Offline mode is active — cloud AI skipped. Local Windows commands, files, and window controls work normally."
            await self.state.log(msg, level="info", component="router")
            return {
                "task_id": "offline",
                "instruction": cleaned,
                "goal": cleaned,
                "intent": route.intent,
                "route_category": route.category,
                "requires_llm": True,
                "summary": msg,
                "status": "cancelled",
                "error": msg,
                "steps": [],
                "started_at": time.time(),
                "finished_at": time.time(),
                "duration_ms": round(intent_ms, 1),
            }

        # Enforce AI provider circuit breaker AND quota guard before invoking cloud LLM.
        if route.requires_llm and self.provider_manager is not None:
            pid = self.provider_manager.active_provider_id
            entry = self.provider_manager.providers.get(pid)
            if entry and entry.breaker.is_open():
                info = entry.breaker.as_dict()
                msg = f"{entry.name} cooldown active ({info['cooldown_remaining_s']}s remaining after HTTP {info['last_status_code'] or 'ERR'}). Local Windows commands still work."
                await self.state.log(msg, level="warning", component="ai")
                return {
                    "task_id": "breaker",
                    "instruction": cleaned,
                    "goal": cleaned,
                    "intent": route.intent,
                    "route_category": route.category,
                    "requires_llm": True,
                    "summary": msg,
                    "status": "failed",
                    "error": msg,
                    "steps": [],
                    "started_at": time.time(),
                    "finished_at": time.time(),
                    "duration_ms": round(intent_ms, 1),
                }
            if entry:
                ok_q, q_msg = entry.quota.can_spend()
                if not ok_q:
                    await self.state.log(q_msg or "Quota guard reached", level="warning", component="ai")
                    return {
                        "task_id": "quota",
                        "instruction": cleaned,
                        "goal": cleaned,
                        "intent": route.intent,
                        "route_category": route.category,
                        "requires_llm": True,
                        "summary": q_msg or "Quota limit reached. Local commands remain available.",
                        "status": "failed",
                        "error": q_msg,
                        "steps": [],
                        "started_at": time.time(),
                        "finished_at": time.time(),
                        "duration_ms": round(intent_ms, 1),
                    }
                entry.quota.spend()

        if self.is_running():
            await self.cancel_current()
            await asyncio.sleep(0.05)

        task_id = str(uuid.uuid4())[:8]
        cancel_event = asyncio.Event()
        self._cancel_event = cancel_event
        # Only trigger background vision inference loop when the command actually needs screen reasoning.
        await self.state.update_intent(cleaned, force=True, trigger_inference=bool(route.requires_llm and route.category == "screen_understanding"))
        self.preferences.record_workflow(cleaned)

        task_doc: dict[str, Any] = {
            "task_id": task_id,
            "source": source,
            "instruction": cleaned,
            "intent": route.intent,
            "route_category": route.category,
            "requires_llm": route.requires_llm,
            "goal": cleaned,
            "summary": route.summary,
            "status": "running" if route.steps else "planning",
            "steps": route.steps,
            "started_at": time.time(),
            "finished_at": None,
            "duration_ms": None,
            "error": None,
            "verification": None,
            "intent_version": self.state.intent.version,
        }
        self.state.current_task = task_doc
        await self._publish_task(task_doc)

        self._active_task = asyncio.create_task(
            self._run_task(task_doc, route, cancel_event),
            name=f"orbit-task-{task_id}",
        )
        return task_doc

    async def _publish_task(self, task_doc: dict[str, Any]) -> None:
        self.state.current_task = dict(task_doc)
        await self.state.events.publish("task_update", dict(task_doc))

    async def _build_plan(self, instruction: str, model: ModelClient | None) -> tuple[str, str, list[dict[str, Any]]]:
        active_app = await asyncio.to_thread(get_active_window_info)
        if active_app:
            self.state.active_app = active_app
        if model is None:
            raise RuntimeError("AI planner is unavailable because MODEL_API_KEY is not configured.")
        await self.state.set_phase("planning")
        frame = None
        if self.state.observation_enabled:
            try:
                frame = await capture_once(self.state)
            except Exception:
                frame = self.state.latest_frame
        plan, usage, elapsed_ms = await model.plan_task(
            instruction,
            app_context=active_app,
            frame=frame,
            max_steps=settings.task_max_steps,
        )
        if self.provider_manager is not None:
            self.provider_manager.record_success(self.provider_manager.active_provider_id)
        self.state.record_usage(usage.prompt_tokens, usage.completion_tokens)
        await self.state.record_metric("task_plan_ms", elapsed_ms)
        await self.state.set_model_status(
            connected=True,
            model=model.model_name,
            latency_ms=round(elapsed_ms, 1),
            last_error=None,
            status_code=200,
            checked_at=time.time(),
        )
        raw_steps = plan.get("steps") or []
        normalized_steps = []
        for idx, step in enumerate(raw_steps, start=1):
            if not isinstance(step, dict):
                continue
            tool = str(step.get("tool", "ask_user")).strip()
            params = step.get("params") if isinstance(step.get("params"), dict) else {}
            title = str(step.get("title", tool)).strip()[:120]
            risk = str(step.get("risk", "medium")).lower()
            if risk not in {"low", "medium", "high"}:
                risk = classify_action_risk(tool, target=title, text=str(params)).level
            normalized_steps.append({
                "id": str(step.get("id", f"s{idx}")),
                "title": title,
                "tool": tool,
                "params": params,
                "risk": risk,
                "verify_hint": str(step.get("verify_hint", ""))[:160],
                "status": "pending",
                "retries": 0,
                "result": None,
                "error": None,
            })
        if not normalized_steps:
            raise RuntimeError("AI planner returned zero executable steps.")
        return (
            str(plan.get("goal") or instruction)[:200],
            str(plan.get("summary") or f"Planned {len(normalized_steps)} step(s)")[:260],
            normalized_steps,
        )

    async def _execute_step(self, step: dict[str, Any], cancel_event: asyncio.Event) -> tuple[bool, str, bool]:
        """Return (ok, message, verified)."""
        tool = step["tool"]
        params = step.get("params") or {}
        title = step["title"]

        assessment = classify_action_risk(tool, target=title, text=str(params), safe_auto_clicks=self.state.safe_auto_clicks)
        effective_risk = "high" if step.get("risk") == "high" else assessment.level
        step["risk"] = effective_risk

        needs_approval = effective_risk == "high" or (
            effective_risk == "medium" and tool not in {"find_files", "describe_screen", "summarize_url", "tinyfish_run"}
        )
        if tool == "ask_user":
            question = str(params.get("question") or title)
            approved = await self.executor.request_external_approval("confirm_step", title, question, effective_risk)
            return (True, "User confirmed", True) if approved else (False, "User declined", False)

        if needs_approval:
            approved = await self.executor.request_external_approval(tool, title, assessment.reason, effective_risk, str(params.get("text", "")))
            self.audit.record("approval", f"{title}: {'approved' if approved else 'rejected'}", risk=effective_risk, outcome="approved" if approved else "rejected")
            if not approved:
                return False, "Action rejected by user or approval timed out", False

        t_exec = time.perf_counter()

        if tool == "open_app":
            query = str(params.get("app", ""))
            res = await asyncio.to_thread(self.discovery.launch_and_verify, query)
            await self.state.record_metric("os_execution_ms", (time.perf_counter() - t_exec) * 1000.0)
            if res.get("ok"):
                app = res.get("app") or {}
                prev_hwnd = self.context.get("last_hwnd")
                wins = app.get("windows") or []
                if prev_hwnd:
                    self.context["prev_hwnd"] = prev_hwnd
                if wins:
                    self.context["last_hwnd"] = wins[0]["hwnd"]
                self.context["last_app_name"] = app.get("name", query)
                self.context.pop("last_ambiguous_matches", None)
                self.audit.record("app_launch", res.get("message", f"Launched {query}"), risk=effective_risk, outcome="verified" if res.get("verified") else "unverified")
                return True, str(res.get("message")), bool(res.get("verified", False))
            if res.get("status") == "ambiguous" and res.get("matches"):
                self.context["last_ambiguous_matches"] = res["matches"]
            self.audit.record("app_launch", res.get("error", query), risk=effective_risk, outcome=str(res.get("status", "failed")))
            return False, str(res.get("error") or "Application not found"), False

        if tool == "set_window_state":
            mode = str(params.get("mode", "restore"))
            target_hwnd = int(params.get("hwnd") or 0)
            if not target_hwnd:
                needle = str(params.get("title") or "").casefold().strip()
                open_wins = await asyncio.to_thread(list_open_windows, 60)
                matched = None
                if needle:
                    matched = next(
                        (w for w in open_wins if needle in str(w.get("title", "")).casefold() or needle in str(w.get("app_name", "")).casefold()),
                        None,
                    )
                else:
                    matched = next((w for w in open_wins if w.get("is_active")), None) or (open_wins[0] if open_wins else None)
                if not matched:
                    return False, f"No open window matched '{needle or 'active window'}'.", False
                target_hwnd = int(matched["hwnd"])
                self.context["last_hwnd"] = target_hwnd
                self.context["last_app_name"] = matched.get("app_name") or matched.get("title")
            res = await asyncio.to_thread(set_window_state, target_hwnd, mode)
            await self.state.record_metric("os_execution_ms", (time.perf_counter() - t_exec) * 1000.0)
            return bool(res.get("ok")), str(res.get("message") or res.get("error") or ""), bool(res.get("verified", False))

        if tool == "system_volume":
            res = await asyncio.to_thread(adjust_system_volume, str(params.get("action", "mute")))
            await self.state.record_metric("os_execution_ms", (time.perf_counter() - t_exec) * 1000.0)
            return bool(res.get("ok")), str(res.get("message") or res.get("error") or ""), bool(res.get("verified", False))

        if tool == "activate_hwnd":
            hwnd = int(params.get("hwnd", 0))
            res = await asyncio.to_thread(activate_hwnd, hwnd)
            await self.state.record_metric("os_execution_ms", (time.perf_counter() - t_exec) * 1000.0)
            return bool(res.get("ok")), str(res.get("message") or res.get("error") or ""), bool(res.get("verified", False))

        if tool == "close_window":
            if params.get("hwnd"):
                res = await asyncio.to_thread(close_hwnd, int(params["hwnd"]))
                await self.state.record_metric("os_execution_ms", (time.perf_counter() - t_exec) * 1000.0)
                self.audit.record("window_close", res.get("message", "Closed window"), risk="low", outcome="verified" if res.get("verified") else "pending")
                return bool(res.get("ok")), str(res.get("message") or res.get("error") or ""), bool(res.get("verified", False))
            needle = str(params.get("title", "")).casefold()
            # Query live Win32 open windows directly so freshly opened apps are always found.
            open_wins = await asyncio.to_thread(list_open_windows, 60)
            target_win = next(
                (w for w in open_wins if needle in str(w.get("title", "")).casefold() or needle in str(w.get("app_name", "")).casefold()),
                None,
            )
            if not target_win:
                wins = await asyncio.to_thread(self.discovery.query_apps, needle, "windowed", 5)
                target_win = next((w for entry in wins for w in entry.get("windows", []) if needle in w["title"].casefold() or needle in entry["name"].casefold()), None)
            if not target_win:
                return False, f"No open window matched '{needle}'.", False
            res = await asyncio.to_thread(close_hwnd, int(target_win["hwnd"]))
            await self.state.record_metric("os_execution_ms", (time.perf_counter() - t_exec) * 1000.0)
            return bool(res.get("ok")), str(res.get("message") or res.get("error") or ""), bool(res.get("verified", False))

        if tool == "open_folder":
            res = await asyncio.to_thread(open_known_folder, str(params.get("folder", "")))
            await self.state.record_metric("os_execution_ms", (time.perf_counter() - t_exec) * 1000.0)
            return bool(res.get("ok")), str(res.get("message") or res.get("error") or ""), bool(res.get("ok"))

        if tool == "open_file":
            res = await asyncio.to_thread(open_user_file, str(params.get("path", "")))
            await self.state.record_metric("os_execution_ms", (time.perf_counter() - t_exec) * 1000.0)
            return bool(res.get("ok")), str(res.get("message") or res.get("error") or ""), bool(res.get("ok"))

        if tool == "focus_window":
            res = await asyncio.to_thread(focus_window, str(params.get("title", "")))
            await self.state.record_metric("os_execution_ms", (time.perf_counter() - t_exec) * 1000.0)
            if res.get("ok") and res.get("window"):
                self.context["prev_hwnd"] = self.context.get("last_hwnd")
                self.context["last_hwnd"] = res["window"]["hwnd"]
                self.context["last_app_name"] = res["window"]["app_name"]
            return bool(res.get("ok")), str(res.get("message") or res.get("error") or ""), bool(res.get("ok"))

        if tool == "open_url":
            res = await asyncio.to_thread(self.browser.navigate_and_verify, str(params.get("url", "")))
            await self.state.record_metric("os_execution_ms", (time.perf_counter() - t_exec) * 1000.0)
            return bool(res.get("ok")), str(res.get("message") or res.get("error") or ""), bool(res.get("verified", False))

        if tool == "find_files":
            res = await asyncio.to_thread(find_files, str(params.get("query", "")), int(params.get("limit", 8)))
            await self.state.record_metric("os_execution_ms", (time.perf_counter() - t_exec) * 1000.0)
            if not res.get("ok"):
                return False, str(res.get("error") or "File search failed"), False
            files = res.get("files") or []
            self.context["last_files"] = files
            if not files:
                return True, res.get("message") or "No matching files found", True
            summary = "; ".join(f"{f['name']}" for f in files[:4])
            return True, f"Found {len(files)} file(s): {summary} — say 'open that' to open the latest.", True

        if tool == "click_element":
            res = await asyncio.to_thread(click_ui_element, str(params.get("name", "")), str(params.get("control_type", "")))
            await self.state.record_metric("os_execution_ms", (time.perf_counter() - t_exec) * 1000.0)
            return bool(res.get("ok")), str(res.get("message") or res.get("error") or ""), bool(res.get("ok"))

        if tool == "type_text":
            text = str(params.get("text", ""))[: settings.max_type_text_chars]
            if not text:
                return False, "Text to type is empty", False
            def _type() -> None:
                import pyautogui
                pyautogui.FAILSAFE = True
                pyautogui.write(text, interval=0.005)
            await asyncio.to_thread(_type)
            await self.state.record_metric("os_execution_ms", (time.perf_counter() - t_exec) * 1000.0)
            return True, f"Typed {len(text)} character(s)", True

        if tool == "press_key":
            key = str(params.get("key", "")).lower().strip()
            if key not in ALLOWED_PRESS_KEYS:
                return False, f"Key '{key}' is not permitted", False
            def _press() -> None:
                import pyautogui
                pyautogui.FAILSAFE = True
                pyautogui.press(key)
            await asyncio.to_thread(_press)
            return True, f"Pressed key '{key}'", True

        if tool == "hotkey":
            keys = tuple(str(k).lower().strip() for k in (params.get("keys") or [])[:4])
            if keys not in ALLOWED_HOTKEYS:
                return False, f"Shortcut {list(keys)} is not permitted", False
            def _hotkey() -> None:
                import pyautogui
                pyautogui.FAILSAFE = True
                pyautogui.hotkey(*keys)
            await asyncio.to_thread(_hotkey)
            return True, f"Executed {'+'.join(keys)}", True

        if tool == "scroll":
            amount = max(-5, min(5, int(params.get("amount", -3))))
            def _scroll() -> None:
                import pyautogui
                pyautogui.FAILSAFE = True
                pyautogui.scroll(amount)
            await asyncio.to_thread(_scroll)
            return True, f"Scrolled {amount}", True

        if tool == "describe_screen":
            model = self.get_model()
            if model is None:
                return False, "Model provider is not configured", False
            await self.state.set_phase("thinking")
            frame = await capture_once(self.state)
            res = await model.describe_screen(frame, str(params.get("question", "")))
            if not res["ok"]:
                return False, str(res.get("error") or "Screen understanding failed"), False
            self.state.record_usage(res["usage"]["prompt_tokens"], res["usage"]["completion_tokens"])
            return True, str(res.get("description", ""))[:500], True

        if tool == "summarize_url":
            fetched = await fetch_url_text(str(params.get("url", "")))
            if not fetched.get("ok"):
                return False, str(fetched.get("error") or "Failed to fetch URL"), False
            model = self.get_model()
            if model is None:
                return True, f"Fetched {fetched['length']} chars from {fetched['url']}", False
            await self.state.set_phase("thinking")
            resp = await model.client.chat.completions.create(
                model=model.model_name,
                messages=[
                    {"role": "system", "content": "Summarize the key points concisely in 3-5 bullet points."},
                    {"role": "user", "content": f"URL: {fetched['url']}\n\n{fetched['text']}"},
                ],
                temperature=0.2,
                max_tokens=280,
                timeout=25.0,
            )
            summary = (resp.choices[0].message.content or "").strip() if resp.choices else ""
            if getattr(resp, "usage", None):
                self.state.record_usage(resp.usage.prompt_tokens or 0, resp.usage.completion_tokens or 0)
            return True, summary or "Summary was empty", bool(summary)

        if tool == "tinyfish_run":
            if self.tinyfish is None or not self.tinyfish.is_configured():
                return False, "Optional TinyFish provider is not configured.", False
            async def _on_evt(evt: dict[str, Any]) -> None:
                await self.state.log(f"[TinyFish Cloud] {str(evt.get('message') or evt.get('type') or 'step')[:160]}", component="tinyfish")
            res = await self.tinyfish.run_automation_sse(str(params.get("url", "")), str(params.get("goal", title)), _on_evt, cancel_event)
            if not res.get("ok"):
                return False, str(res.get("error") or "TinyFish failed"), False
            return True, str(res.get("result") or "TinyFish workflow completed")[:450], True

        if tool == "draft_email":
            return True, f"Draft ready (NOT sent) — To: {params.get('to', '')} | Subject: {params.get('subject', '')} | {str(params.get('body', ''))[:300]}", True

        return False, f"Unknown tool '{tool}'", False

    async def _brief_success_phase(self) -> None:
        await self.state.set_phase("success")
        await asyncio.sleep(2.2)
        if self.state.agent_phase == "success":
            await self.state.set_phase("paused" if self.state.paused else "idle")

    async def _run_task(self, task_doc: dict[str, Any], route: RouteDecision, cancel_event: asyncio.Event) -> None:
        started_perf = time.perf_counter()
        model = self.get_model()

        try:
            self.context["last_instruction"] = task_doc["instruction"]
            await self.state.log(f"Routed [{route.category}] ({'LLM' if route.requires_llm else 'LOCAL'}): {task_doc['instruction']}", component="router")

            if route.category == "general_question":
                if model is None:
                    raise RuntimeError("MODEL_API_KEY is missing in backend/.env.")
                await self.state.set_phase("thinking")
                answer, usage, elapsed_ms = await model.answer_question(task_doc["instruction"], self.state.active_app)
                self.state.record_usage(usage.prompt_tokens, usage.completion_tokens)
                await self.state.record_metric("model_stream_duration_ms", elapsed_ms)
                task_doc["steps"] = [{"id": "s1", "title": "Answer question", "tool": "gemini_qa", "risk": "low", "status": "completed", "result": answer, "error": None}]
                task_doc["status"] = "completed"
                task_doc["summary"] = answer[:260]
                if self.tts and answer:
                    self.tts.speak_async(answer[:160])
                asyncio.create_task(self._brief_success_phase())
                return

            if not task_doc["steps"]:
                goal, summary, steps = await self._build_plan(task_doc["instruction"], model)
                task_doc["goal"] = goal
                task_doc["summary"] = summary
                task_doc["steps"] = steps
                task_doc["status"] = "running"
                await self._publish_task(task_doc)

            await self.state.set_phase("executing")
            idx = 0
            while idx < len(task_doc["steps"]):
                if cancel_event.is_set() or not self.state.running:
                    raise asyncio.CancelledError()
                step = task_doc["steps"][idx]
                step["status"] = "running"
                await self._publish_task(task_doc)

                try:
                    ok, msg, verified = await self._execute_step(step, cancel_event)
                except asyncio.CancelledError:
                    raise
                except Exception as exc:
                    ok, msg, verified = False, str(exc), False

                if ok:
                    step["status"] = "completed"
                    step["result"] = msg
                    step["verified"] = verified
                    step["error"] = None
                    self.state.actions_executed += 1
                    await self.state.log(f"{'Verified' if verified else 'Executed'}: {step['title']} — {msg[:180]}", component="tasks")
                    await self._publish_task(task_doc)
                    idx += 1
                    continue

                step["error"] = msg
                step["retries"] += 1
                await self.state.log(f"Step failed: {step['title']} — {msg}", level="warning", component="tasks")

                if step["retries"] <= settings.task_max_retries and model is not None and route.requires_llm and "rejected" not in msg.casefold():
                    try:
                        await self.state.set_phase("planning")
                        active_app = await asyncio.to_thread(get_active_window_info)
                        replan, usage = await model.replan_step(task_doc["goal"], step, msg, app_context=active_app)
                        self.state.record_usage(usage.prompt_tokens, usage.completion_tokens)
                        if replan.get("strategy") == "retry_modified" and isinstance(replan.get("replacement_step"), dict):
                            rep = replan["replacement_step"]
                            step["status"] = "skipped"
                            task_doc["steps"].insert(idx + 1, {
                                "id": f"{step['id']}_r{step['retries']}",
                                "title": str(rep.get("title", "Replanned step"))[:120],
                                "tool": str(rep.get("tool", "ask_user")),
                                "params": rep.get("params") if isinstance(rep.get("params"), dict) else {},
                                "risk": str(rep.get("risk", "medium")),
                                "verify_hint": str(rep.get("verify_hint", ""))[:160],
                                "status": "pending",
                                "retries": step["retries"],
                                "result": None,
                                "error": None,
                            })
                            await self._publish_task(task_doc)
                            await self.state.set_phase("executing")
                            idx += 1
                            continue
                    except Exception:
                        pass

                step["status"] = "failed"
                task_doc["status"] = "failed"
                task_doc["error"] = msg
                await self.state.set_phase("error")
                await self.state.set_conversation_state(ConversationState.ERROR)
                if self.tts:
                    self.tts.play_chime_async("error")
                    self.tts.speak_async(msg[:120])
                await self._publish_task(task_doc)
                break

            if task_doc["status"] == "running":
                task_doc["status"] = "completed"
                await self.state.set_conversation_state(ConversationState.VERIFYING)
                t_ver = time.perf_counter()
                if route.requires_llm and model is not None:
                    try:
                        active_app = await asyncio.to_thread(get_active_window_info)
                        verification, usage = await model.verify_completion(
                            task_doc["goal"],
                            [{"title": s["title"], "status": s["status"], "result": s["result"]} for s in task_doc["steps"]],
                            app_context=active_app,
                        )
                        self.state.record_usage(usage.prompt_tokens, usage.completion_tokens)
                        task_doc["verification"] = verification
                    except Exception:
                        pass
                await self.state.record_metric("result_verification_ms", (time.perf_counter() - t_ver) * 1000.0)
                last_result = task_doc["steps"][-1].get("result") if task_doc["steps"] else ""
                if self.tts:
                    self.tts.play_chime_async("success")
                    if last_result:
                        await self.state.set_conversation_state(ConversationState.RESPONDING)
                        self.tts.speak_async(str(last_result)[:130])
                self.audit.record("task_completed", task_doc["goal"], risk="low", outcome="completed")
                asyncio.create_task(self._brief_success_phase())
        except asyncio.CancelledError:
            task_doc["status"] = "cancelled"
            task_doc["error"] = "Cancelled by user"
            await self.state.set_phase("paused" if self.state.paused else "idle")
        except Exception as exc:
            code, safe_err = classify_model_error(exc)
            if self.provider_manager is not None and code in {401, 403, 429, 500, 502, 503, 504}:
                self.provider_manager.record_failure(self.provider_manager.active_provider_id, safe_err, status_code=code)
            task_doc["status"] = "failed"
            task_doc["error"] = safe_err
            await self.state.set_phase("error")
            self.audit.record("task_failed", safe_err, risk="low", outcome="failed")
            await self.state.log(f"Task error: {safe_err}", level="error", component="tasks")
        finally:
            task_doc["finished_at"] = time.time()
            task_doc["duration_ms"] = round((time.perf_counter() - started_perf) * 1000.0, 1)
            await self._publish_task(task_doc)
            await self.state.record_task_history(task_doc)
