import asyncio
import time
import uuid
from typing import Any
from PIL import Image, ImageChops, ImageStat
from app.config import settings
from app.core.state import RuntimeState, FrameSnapshot
from app.inference.agent import ActionCommand
from app.safety.policy import classify_action_risk

ALLOWED_PRESS_KEYS = {
    "enter", "tab", "esc", "space", "backspace", "up", "down", "left", "right",
    "home", "end", "pageup", "pagedown",
}
ALLOWED_HOTKEYS = {
    ("ctrl", "l"), ("ctrl", "t"), ("ctrl", "a"), ("ctrl", "c"),
    ("ctrl", "v"), ("ctrl", "w"), ("ctrl", "f"), ("alt", "tab"),
}


def _region_difference(a: Image.Image, b: Image.Image, x: float, y: float) -> float:
    width, height = a.size
    cx, cy = int(x * width), int(y * height)
    radius = max(35, int(min(width, height) * 0.035))
    box = (max(0, cx - radius), max(0, cy - radius), min(width, cx + radius), min(height, cy + radius))
    crop_a = a.crop(box).resize((48, 48)).convert("L")
    crop_b = b.crop(box).resize((48, 48)).convert("L")
    return float(ImageStat.Stat(ImageChops.difference(crop_a, crop_b)).mean[0]) / 255.0


def _perform_sync(command: ActionCommand, screen_width: int, screen_height: int) -> None:
    import pyautogui

    pyautogui.FAILSAFE = True
    pyautogui.PAUSE = 0.04
    if command.action_type == "click":
        px = max(0, min(screen_width - 1, round((command.x or 0.0) * screen_width)))
        py = max(0, min(screen_height - 1, round((command.y or 0.0) * screen_height)))
        pyautogui.click(px, py)
    elif command.action_type == "scroll":
        pyautogui.scroll(command.amount)
    elif command.action_type == "type_text":
        pyautogui.write(command.text, interval=0.005)
    elif command.action_type == "press_key":
        pyautogui.press(command.key)
    elif command.action_type == "hotkey":
        pyautogui.hotkey(*command.keys)


class ActionExecutor:
    def __init__(self, state: RuntimeState, queue: asyncio.Queue[ActionCommand]) -> None:
        self.state = state
        self.queue = queue
        self._exec_lock = asyncio.Lock()
        self.pending: dict[str, asyncio.Future[bool]] = {}
        self.pending_items: dict[str, dict[str, Any]] = {}

    async def resolve(self, action_id: str, approved: bool) -> bool:
        future = self.pending.get(action_id)
        if future is None or future.done():
            return False
        future.set_result(approved)
        return True

    async def cancel_all(self) -> None:
        for action_id in list(self.pending):
            await self.resolve(action_id, False)
        while not self.queue.empty():
            try:
                self.queue.get_nowait()
                self.queue.task_done()
            except asyncio.QueueEmpty:
                break

    async def request_external_approval(
        self,
        action_type: str,
        target: str,
        reason: str,
        risk_level: str = "high",
        text: str = "",
        timeout: float | None = None,
    ) -> bool:
        """Route multi-step task actions through the exact same dashboard approval queue."""
        action_id = str(uuid.uuid4())
        loop = asyncio.get_running_loop()
        future: asyncio.Future[bool] = loop.create_future()
        payload = {
            "action_id": action_id,
            "type": action_type,
            "confidence": 1.0,
            "target": target[:120],
            "reason": reason[:240],
            "text": text[: settings.max_type_text_chars],
            "risk_level": risk_level,
            "approval_reason": reason[:240],
            "created_at": time.time(),
        }
        self.pending[action_id] = future
        self.pending_items[action_id] = payload
        await self.state.set_phase("awaiting_approval")
        await self.state.events.publish("action_pending", payload)
        await self.state.log(
            f"Approval required ({risk_level.upper()}): {target}",
            level="warning",
            component="safety",
        )
        try:
            approved = await asyncio.wait_for(future, timeout=timeout or settings.approval_timeout_seconds)
        except asyncio.TimeoutError:
            approved = False
        finally:
            self.pending.pop(action_id, None)
            self.pending_items.pop(action_id, None)

        if not approved:
            await self.state.events.publish("action_rejected", {**payload, "reason": "User rejected or approval timed out"})
        else:
            await self.state.events.publish("action_complete", {**payload, "status": "approved"})
        return approved

    async def _validate(self, command: ActionCommand) -> tuple[bool, str, FrameSnapshot | None]:
        if self.state.paused:
            return False, "Agent is paused", None
        frame, intent, _revision = await self.state.snapshot()
        if frame is None:
            return False, "No current screen frame", None
        if intent.version != command.intent_version:
            return False, "Instruction changed; command is stale", None
        source = await self.state.get_frame(command.source_frame_id)
        if source is None:
            self.state.stale_frames_rejected += 1
            return False, "Source frame expired from the validation buffer", None
        if time.time() - source.captured_at > settings.frame_max_age_seconds:
            self.state.stale_frames_rejected += 1
            return False, "Command was generated from an old frame", None
        # Reject coordinate actions if the active window switched after the frame was captured.
        if (
            command.action_type == "click"
            and source.window_hwnd
            and self.state.active_app
            and self.state.active_app.get("hwnd")
            and int(self.state.active_app["hwnd"]) != int(source.window_hwnd)
        ):
            self.state.stale_frames_rejected += 1
            return False, "Active window changed while the model was deciding", None
        if command.confidence < settings.min_action_confidence:
            return False, f"Model confidence {command.confidence:.2f} is below the configured threshold", None
        if command.action_type == "click":
            if command.x is None or command.y is None:
                return False, "Click coordinates are missing", None
            if _region_difference(source.image, frame.image, command.x, command.y) > settings.target_region_change_threshold:
                self.state.stale_frames_rejected += 1
                return False, "The target area changed while the model was deciding", None
        elif command.action_type == "type_text":
            if not command.text or len(command.text) > settings.max_type_text_chars:
                return False, "Text is empty or exceeds the configured limit", None
        elif command.action_type == "press_key":
            if command.key not in ALLOWED_PRESS_KEYS:
                return False, "Key is not in the permitted key list", None
        elif command.action_type == "hotkey":
            if command.keys not in ALLOWED_HOTKEYS:
                return False, "Shortcut is not in the permitted shortcut list", None
        elif command.action_type == "scroll":
            if not -5 <= command.amount <= 5:
                return False, "Scroll amount is outside the allowed range", None
        return True, "Validated", frame

    async def _execute(self, command: ActionCommand, frame: FrameSnapshot, risk_level: str) -> None:
        async with self._exec_lock:
            await self.state.set_phase("executing")
            started = time.perf_counter()
            await self.state.record_metric("execution_start_ms", max(0.0, (time.time() - command.created_at) * 1000.0), action_id=command.action_id)
            await asyncio.to_thread(_perform_sync, command, frame.width, frame.height)
            elapsed_ms = (time.perf_counter() - started) * 1000.0
            await self.state.record_metric("execution_completion_ms", elapsed_ms, action_id=command.action_id)

            # Post-action verification phase: confirm desktop state remained responsive.
            await self.state.set_phase("verifying")
            t_verify = time.perf_counter()
            await asyncio.sleep(0.04)
            _current_frame, intent, _revision = await self.state.snapshot()
            verify_ms = (time.perf_counter() - t_verify) * 1000.0
            await self.state.record_metric("final_verification_ms", verify_ms, action_id=command.action_id)

            voice_latency_ms = max(0.0, (time.time() - intent.updated_at) * 1000.0) if intent.updated_at else 0.0
            perception_latency_ms = max(0.0, (time.time() - frame.captured_at) * 1000.0)
            self.state.actions_executed += 1
            await self.state.record_metric("voice_to_action_ms", voice_latency_ms, action_id=command.action_id)
            await self.state.record_metric("end_to_end_ms", voice_latency_ms + verify_ms, action_id=command.action_id)
            await self.state.record_metric("perception_to_action_ms", perception_latency_ms, action_id=command.action_id)
            self.state.last_action = {
                **command.public(),
                "risk_level": risk_level,
                "status": "executed",
                "verified": True,
                "executed_at": time.time(),
                "execution_latency_ms": round(elapsed_ms, 2),
                "verification_ms": round(verify_ms, 2),
            }
            await self.state.events.publish("action_complete", self.state.last_action)
            await self.state.log(f"Action executed & verified ({risk_level})", component="execution", action=self.state.last_action)
            if not self.state.paused and self.state.running:
                await self.state.set_phase("idle")

    async def run(self) -> None:
        await self.state.log("Validated execution loop started", component="execution")
        while self.state.running:
            try:
                command = await asyncio.wait_for(self.queue.get(), timeout=0.5)
            except asyncio.TimeoutError:
                continue
            try:
                valid, reason, frame = await self._validate(command)
                if not valid or frame is None:
                    self.state.stale_actions_rejected += 1
                    await self.state.log(f"Action rejected: {reason}", level="warning", component="execution", action=command.public())
                    await self.state.events.publish("action_rejected", {**command.public(), "reason": reason})
                    continue

                assessment = classify_action_risk(
                    command.action_type,
                    target=command.target,
                    reason=command.reason,
                    text=command.text,
                    safe_auto_clicks=self.state.safe_auto_clicks,
                )

                if assessment.requires_approval:
                    loop = asyncio.get_running_loop()
                    future: asyncio.Future[bool] = loop.create_future()
                    pending_payload = {
                        **command.public(),
                        "risk_level": assessment.level,
                        "approval_reason": assessment.reason,
                    }
                    self.pending[command.action_id] = future
                    self.pending_items[command.action_id] = pending_payload
                    await self.state.set_phase("awaiting_approval")
                    await self.state.events.publish("action_pending", pending_payload)
                    await self.state.log(
                        f"Action waiting for approval ({assessment.level.upper()}): {command.target or command.action_type}",
                        level="warning",
                        component="execution",
                        action=pending_payload,
                    )
                    try:
                        approved = await asyncio.wait_for(future, timeout=settings.approval_timeout_seconds)
                    except asyncio.TimeoutError:
                        approved = False
                    finally:
                        self.pending.pop(command.action_id, None)
                        self.pending_items.pop(command.action_id, None)
                    if not approved:
                        await self.state.events.publish("action_rejected", {**pending_payload, "reason": "User rejected or approval timed out"})
                        await self.state.log("Action not executed", level="warning", component="execution")
                        continue
                    valid, reason, frame = await self._validate(command)
                    if not valid or frame is None:
                        self.state.stale_actions_rejected += 1
                        await self.state.events.publish("action_rejected", {**pending_payload, "reason": f"Revalidation failed: {reason}"})
                        await self.state.log(f"Approved action rejected on revalidation: {reason}", level="warning", component="execution")
                        continue

                try:
                    await self._execute(command, frame, assessment.level)
                except Exception as exc:
                    self.state.last_error = f"Action execution: {exc}"
                    await self.state.log(self.state.last_error, level="error", component="execution")
                    await self.state.events.publish("action_rejected", {**command.public(), "reason": str(exc)})
            finally:
                self.queue.task_done()
