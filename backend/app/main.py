import asyncio
import base64
from contextlib import asynccontextmanager
import os
from pathlib import Path
import statistics
import time
from typing import Any

from fastapi import FastAPI, HTTPException, Query, Request, WebSocket, WebSocketDisconnect
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field

from app.audio.capture import list_input_devices
from app.audio.transcriber import microphone_listen_loop
from app.audio.tts import LocalTTS, list_tts_voices
from app.audio.wake_engine import ConversationState
from app.benchmarks.engine import run_pipeline_benchmark
from app.core.latency import percentile
from app.automation.windows_desktop import (
    automation_capabilities,
    get_active_window_info,
    inspect_active_ui_elements,
    list_open_windows,
    load_app_permissions,
    open_known_folder,
    open_user_file,
    save_app_permission,
)
from app.config import BACKEND_DIR, settings
from app.core.events import EventHub
from app.core.state import RuntimeState
from app.discovery.registry import DiscoveryRegistry, activate_hwnd, close_hwnd
from app.execution.runner import ActionExecutor
from app.inference.agent import ActionCommand, inference_loop
from app.inference.model_client import (
    ModelClient,
    classify_model_error,
    detect_provider_name,
    register_redacted_secrets,
)
from app.memory.preferences import PreferencesStore
from app.perception.screen import capture_once, screen_capture_loop
from app.providers.gemini_pool import GeminiKeyPool
from app.providers.manager import AIProviderManager
from app.providers.ollama import OllamaClient
from app.providers.tinyfish import TinyFishClient
from app.security.audit import AuditLogger
from app.security.secrets import read_secret, secret_source_status, store_secret
from app.tasks.engine import TaskEngine

APP_VERSION = "1.0.0"

events = EventHub()
state = RuntimeState(events)
state.safe_auto_clicks = settings.allow_safe_auto_clicks
action_queue: asyncio.Queue[ActionCommand] = asyncio.Queue(maxsize=20)
executor = ActionExecutor(state, action_queue)
discovery = DiscoveryRegistry()
preferences = PreferencesStore()
audit = AuditLogger()
tinyfish_client = TinyFishClient()
ollama_client = OllamaClient()
gemini_pool = GeminiKeyPool(base_url=settings.model_api_base_url, env_key=settings.model_api_key)
provider_manager = AIProviderManager(ollama=ollama_client, gemini_pool=gemini_pool)
local_tts = LocalTTS(enabled=bool(preferences.get().get("tts_enabled", settings.tts_enabled)))
model_client: ModelClient | None = None
task_engine = TaskEngine(
    state,
    executor,
    lambda: model_client,
    discovery=discovery,
    preferences=preferences,
    audit=audit,
    tinyfish=tinyfish_client,
    tts=local_tts,
    provider_manager=provider_manager,
)


def _init_model_client() -> ModelClient | None:
    """Resolve Gemini credentials strictly from backend environment variables (GEMINI_API_KEY_1..N / MODEL_API_KEY)."""
    preferred = str(preferences.get().get("preferred_model") or "").strip()
    gemini_pool.reload_env_keys()
    register_redacted_secrets(gemini_pool.all_secrets())
    try:
        return ModelClient(model_name=preferred or None, key_pool=gemini_pool)
    except Exception:
        return None


async def _handle_voice_barge_in() -> None:
    """Stop TTS immediately when sustained user speech arrives."""
    local_tts.stop()
    await state.mark_interrupted(duration_s=1.0, reason="User barge-in stopped spoken feedback")


async def _handle_voice_command(text: str) -> None:
    """Automatically execute transcribed voice commands (respecting privacy mute)."""
    if state.mic_muted:
        return
    try:
        await task_engine.start_task(text, source="voice")
    except Exception as exc:
        await state.log(f"Voice task error: {exc}", level="error", component="audio")


@asynccontextmanager
async def lifespan(app: FastAPI):
    global model_client
    cred_tf = read_secret("TINYFISH_API_KEY")
    if cred_tf:
        settings.tinyfish_api_key = cred_tf

    model_client = _init_model_client()
    if model_client is not None:
        await state.set_model_status(
            provider=model_client.provider_name,
            model=model_client.model_name,
            configured_model=settings.model_name,
            connected=False,
            last_error=None,
        )
    else:
        state.last_error = "MODEL_API_KEY is not configured. Open AI Diagnostics or Settings to configure."
        await state.set_model_status(
            provider=detect_provider_name(settings.model_api_base_url),
            model=settings.model_name,
            configured_model=settings.model_name,
            connected=False,
            last_error=state.last_error,
        )

    # Restore saved voice permission & privacy mute state (never secretly captures audio).
    prefs = preferences.get()
    state.wake_word_phrase = str(prefs.get("wake_word_phrase") or "hey orbit")
    state.wake_word_enabled = prefs.get("voice_mode") == "wake_word"
    state.wake_ack_phrase = str(prefs.get("wake_ack_phrase") or "Hmm?")
    state.sound_effects_enabled = bool(prefs.get("sound_effects_enabled", True))
    state.tts_voice = str(prefs.get("tts_voice") or "")
    local_tts.sound_effects = state.sound_effects_enabled
    local_tts.voice_name = state.tts_voice
    if prefs.get("follow_up_window_seconds"):
        state.conversation.follow_up_window_seconds = float(prefs["follow_up_window_seconds"])
    state.mic_permission_granted = bool(prefs.get("mic_permission_granted", False))
    state.mic_muted = bool(prefs.get("mic_muted", False))
    state.offline_mode = bool(prefs.get("offline_mode", False))
    state.mic_enabled = state.mic_permission_granted and not state.mic_muted
    provider_manager.allow_paid_failover = bool(prefs.get("allow_paid_failover", False))
    if prefs.get("preferred_provider") in provider_manager.providers:
        provider_manager.active_provider_id = str(prefs["preferred_provider"])

    tasks = [
        asyncio.create_task(screen_capture_loop(state), name="observe-screen"),
        asyncio.create_task(
            microphone_listen_loop(
                state,
                on_final_command=_handle_voice_command,
                on_barge_in=_handle_voice_barge_in,
                is_tts_speaking=lambda: local_tts.recently_spoke(0.45),
                tts=local_tts,
            ),
            name="listen-microphone",
        ),
        asyncio.create_task(inference_loop(state, action_queue, lambda: model_client), name="infer"),
        asyncio.create_task(executor.run(), name="execute"),
        asyncio.create_task(asyncio.to_thread(discovery.refresh_full), name="initial-discovery"),
        asyncio.create_task(ollama_client.probe(), name="initial-ollama-probe"),
    ]
    audit.record("startup", f"ORBIT v{APP_VERSION} backend started", risk="low", outcome="ok")
    await state.log(f"ORBIT v{APP_VERSION} online", component="startup")
    app.state.executor = executor
    app.state.runtime = state
    app.state.task_engine = task_engine
    app.state.discovery = discovery
    try:
        yield
    finally:
        state.running = False
        local_tts.stop()
        await task_engine.cancel_current()
        await executor.cancel_all()
        for task in tasks:
            task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)
        await gemini_pool.close_all()
        if model_client is not None:
            await model_client.close()


app = FastAPI(title="ORBIT — Operation Theater AI", version=APP_VERSION, lifespan=lifespan)
app.add_middleware(
    CORSMiddleware,
    allow_origins=[
        "http://localhost:5173",
        "http://127.0.0.1:5173",
        "http://127.0.0.1:8765",
        "http://localhost:8765",
        "https://orbit-six-ashy.vercel.app",
    ],
    allow_origin_regex=r"^https://orbit[a-z0-9-]*\.vercel\.app$",
    allow_credentials=False,
    allow_methods=["GET", "POST"],
    allow_headers=["Content-Type"],
)


@app.middleware("http")
async def _private_network_cors_header(request: Request, call_next):
    response = await call_next(request)
    # Allow Chromium/Brave on https://*.vercel.app to reach local http://127.0.0.1:8765.
    if request.headers.get("access-control-request-private-network") == "true":
        response.headers["Access-Control-Allow-Private-Network"] = "true"
    return response


# ── Pydantic models ──────────────────────────────────────────────────────────

class SafeAutoRequest(BaseModel):
    enabled: bool


class ModelSwitchRequest(BaseModel):
    model_name: str = Field(..., min_length=1, max_length=120)


class ModelTestRequest(BaseModel):
    model_name: str | None = None


class ScreenTestRequest(BaseModel):
    question: str | None = None
    model_name: str | None = None


class PerceptionToggleRequest(BaseModel):
    observation_enabled: bool | None = None
    preview_enabled: bool | None = None


class AudioControlRequest(BaseModel):
    mic_enabled: bool | None = None
    push_to_talk: bool | None = None
    wake_word_enabled: bool | None = None
    wake_word_phrase: str | None = None


class AudioPermissionRequest(BaseModel):
    granted: bool


class OfflineModeRequest(BaseModel):
    enabled: bool


class AudioMuteRequest(BaseModel):
    muted: bool


class ProviderSelectRequest(BaseModel):
    provider_id: str = Field(..., pattern="^(gemini|openai|ollama|custom)$")
    model_name: str | None = None
    allow_paid_failover: bool | None = None


class TtsControlRequest(BaseModel):
    enabled: bool


class VoiceSettingsRequest(BaseModel):
    wake_ack_phrase: str | None = Field(default=None, max_length=60)
    sound_effects_enabled: bool | None = None
    tts_voice: str | None = Field(default=None, max_length=120)
    follow_up_window_seconds: float | None = Field(default=None, ge=3.0, le=60.0)


class TaskCreateRequest(BaseModel):
    instruction: str = Field(..., min_length=2, max_length=600)


class AppPermissionRequest(BaseModel):
    app_id: str = Field(..., min_length=1, max_length=60)
    allowed: bool
    risk_tier: str | None = None
    display_name: str | None = None


class LaunchAppRequest(BaseModel):
    app: str = Field(..., min_length=1, max_length=160)


class HwndRequest(BaseModel):
    hwnd: int = Field(..., gt=0)


class TinyFishRunRequest(BaseModel):
    url: str = Field(..., min_length=4, max_length=500)
    goal: str = Field(..., min_length=2, max_length=500)


class FolderOpenRequest(BaseModel):
    folder: str = Field(..., min_length=1, max_length=40)


class FileOpenRequest(BaseModel):
    path: str = Field(..., min_length=1, max_length=500)


class PreferencesPatchRequest(BaseModel):
    voice_mode: str | None = None
    tts_enabled: bool | None = None
    wake_word_phrase: str | None = None
    preferred_model: str | None = None
    auto_start_on_login: bool | None = None
    app_aliases: dict[str, str] | None = None


class CredentialSaveRequest(BaseModel):
    name: str = Field(..., pattern="^(MODEL_API_KEY|TINYFISH_API_KEY)$")
    value: str = Field(..., min_length=8, max_length=256)


class BenchmarkRequest(BaseModel):
    instruction: str = Field(default="Click the browser address bar.", min_length=2, max_length=200)
    repeats: int = Field(default=3, ge=1, le=10)
    model_name: str | None = None


class PipelineBenchmarkRequest(BaseModel):
    repeats: int = Field(default=1, ge=1, le=5)
    simulated_inference_ms: float = Field(default=120.0, ge=20.0, le=1000.0)
    use_real_capture: bool = True


class GeminiKeyAddRequest(BaseModel):
    label: str = Field(default="", max_length=60)
    api_key: str = Field(..., min_length=12, max_length=256)
    enabled: bool = True


class GeminiKeyToggleRequest(BaseModel):
    enabled: bool


class GeminiKeyRenameRequest(BaseModel):
    label: str = Field(..., min_length=1, max_length=60)


# ── Core Health, Status & Control ────────────────────────────────────────────

@app.get("/health")
@app.get("/api/health")
async def health():
    return {
        "status": "ok",
        "service": "orbit",
        "version": APP_VERSION,
        "pid": os.getpid(),
        "uptime_s": round(time.time() - state.started_at, 1),
        "running": state.running,
        "paused": state.paused,
        "mic_state": state.mic_state,
    }


@app.get("/api/status")
async def get_status():
    return await state.status()


@app.post("/api/control/start")
async def start_agent():
    state.paused = False
    await state.set_phase("idle")
    state.inference_event.set()
    audit.record("agent_start", "Agent resumed by user")
    await state.log("Agent resumed by user", component="control")
    return {"ok": True, "paused": state.paused}


@app.post("/api/control/pause")
async def pause_agent():
    state.paused = True
    await state.set_phase("paused")
    audit.record("agent_pause", "Agent paused by user")
    await state.log("Agent paused by user", component="control")
    return {"ok": True, "paused": state.paused}


@app.post("/api/control/stop")
async def stop_agent():
    state.paused = True
    state.push_to_talk_active = False
    state.mic_enabled = False
    local_tts.stop()
    await task_engine.cancel_current()
    await executor.cancel_all()
    state.inference_event.set()
    state.intent_event.set()
    await state.mark_interrupted(duration_s=2.0, reason="Emergency stop triggered")
    audit.record("emergency_stop", "Emergency stop triggered", risk="high", outcome="stopped")
    await state.log("Emergency stop — tasks cancelled, queue cleared, microphone off", level="warning", component="control")
    return {"ok": True, "paused": state.paused, "running": state.running}


@app.post("/api/control/safe-auto")
async def set_safe_auto(request: SafeAutoRequest):
    state.safe_auto_clicks = request.enabled
    audit.record("safe_auto_toggle", f"Safe auto-execution set to {request.enabled}", risk="medium")
    await state.log(
        "Safe auto-execution enabled (low-risk only; high-risk always require approval)"
        if request.enabled else "Safe auto-execution disabled (manual approval required)",
        level="warning" if request.enabled else "info",
        component="control",
    )
    return {"ok": True, "safe_auto_clicks": state.safe_auto_clicks}


@app.post("/api/actions/{action_id}/approve")
async def approve_action(action_id: str):
    ok = await executor.resolve(action_id, True)
    if not ok:
        raise HTTPException(status_code=404, detail="Pending action not found or already resolved")
    return {"ok": True}


@app.post("/api/actions/{action_id}/reject")
async def reject_action(action_id: str):
    ok = await executor.resolve(action_id, False)
    if not ok:
        raise HTTPException(status_code=404, detail="Pending action not found or already resolved")
    return {"ok": True}


# ── Autonomous Windows Discovery Engine ──────────────────────────────────────

@app.get("/api/discovery/apps")
async def discovery_apps(
    q: str = Query(default="", max_length=120),
    filter: str = Query(default="all", pattern="^(all|installed|running|windowed|launchable)$"),
    limit: int = Query(default=120, ge=1, le=300),
):
    items = await asyncio.to_thread(discovery.query_apps, q, filter, limit)
    return {
        "summary": discovery.summary(),
        "apps": items,
        "capabilities": automation_capabilities(),
    }


@app.post("/api/discovery/refresh")
async def discovery_refresh(full: bool = True):
    summary = await asyncio.to_thread(discovery.refresh_full if full else discovery.refresh_runtime)
    await state.log(
        f"Desktop discovery updated: {summary['total_discovered']} apps ({summary['running_count']} running, {summary['launchable_count']} launchable)",
        component="discovery",
    )
    return {"ok": True, "summary": summary}


@app.post("/api/discovery/launch")
async def discovery_launch(request: LaunchAppRequest):
    res = await asyncio.to_thread(discovery.launch_and_verify, request.app)
    audit.record("manual_launch", res.get("message") or res.get("error") or request.app, outcome="ok" if res.get("ok") else "failed")
    return res


@app.post("/api/discovery/activate")
async def discovery_activate(request: HwndRequest):
    return await asyncio.to_thread(activate_hwnd, request.hwnd)


@app.post("/api/discovery/close")
async def discovery_close(request: HwndRequest):
    res = await asyncio.to_thread(close_hwnd, request.hwnd)
    audit.record("window_close", f"HWND {request.hwnd}: {res.get('message')}", outcome="ok" if res.get("ok") else "failed")
    return res


# ── Preferences, Memory, Audit Log & Credential Manager ──────────────────────

@app.get("/api/preferences")
async def get_preferences():
    return preferences.get()


@app.post("/api/preferences")
async def update_preferences(request: PreferencesPatchRequest):
    updated = preferences.update(request.model_dump(exclude_none=True))
    if request.tts_enabled is not None:
        local_tts.enabled = request.tts_enabled
    if request.wake_word_phrase is not None:
        state.wake_word_phrase = request.wake_word_phrase
    audit.record("preferences_updated", "User updated local preferences")
    return {"ok": True, "preferences": updated}


@app.post("/api/preferences/clear")
async def clear_preferences():
    cleared = preferences.clear()
    audit.record("preferences_cleared", "User cleared stored preferences & workflow memory")
    return {"ok": True, "preferences": cleared}


@app.get("/api/audit")
async def get_audit_log(limit: int = Query(default=40, ge=1, le=200)):
    return {"items": audit.recent(limit)}


@app.post("/api/audit/clear")
async def clear_audit_log():
    audit.clear()
    return {"ok": True}


@app.get("/api/security/secrets")
async def get_secret_sources():
    """Return ONLY storage location metadata — never any secret value."""
    return {
        "secrets": [
            secret_source_status("MODEL_API_KEY", settings.model_api_key),
            secret_source_status("TINYFISH_API_KEY", settings.tinyfish_api_key),
        ],
        "api_bound_to": settings.host,
        "screenshots_persisted": False,
    }


# Remove frontend credential write endpoint; credentials stay backend-env only.


# ── AI Provider Diagnostics & TinyFish ───────────────────────────────────────

@app.get("/api/ai/status")
async def get_ai_status():
    compact = gemini_pool.compact_status(connected_hint=state.model_status.get("connected"))
    return {
        "provider_status": compact,
        "connected": compact == "Connected" and bool(state.model_status.get("connected")),
        "provider": model_client.provider_name if model_client else detect_provider_name(settings.model_api_base_url),
        "model": model_client.model_name if model_client else settings.model_name,
        "latency_ms": state.model_status.get("latency_ms"),
        "status_code": state.model_status.get("status_code"),
        "error_category": state.model_status.get("error_category"),
        "last_error": state.model_status.get("last_error"),
        "checked_at": state.model_status.get("checked_at"),
        "api_key_configured": gemini_pool.total_count() > 0,
    }


@app.get("/api/ai/models")
async def list_ai_models():
    if model_client is None:
        raise HTTPException(status_code=503, detail="MODEL_API_KEY is not configured")
    return await model_client.list_models()


@app.post("/api/ai/model")
async def switch_ai_model(request: ModelSwitchRequest):
    if model_client is None:
        raise HTTPException(status_code=503, detail="MODEL_API_KEY is not configured")
    new_model = model_client.set_model(request.model_name)
    preferences.update({"preferred_model": new_model})
    await state.set_model_status(model=new_model, configured_model=settings.model_name, last_error=None)
    await state.log(f"Active runtime model set to {new_model}", component="ai")
    return {"ok": True, "model": new_model, "configured_model": settings.model_name}


@app.post("/api/ai/test-connection")
async def test_ai_connection(request: ModelTestRequest | None = None):
    if model_client is None:
        msg = "MODEL_API_KEY is missing. Add it via backend/.env or Windows Credential Manager."
        await state.set_model_status(connected=False, last_error=msg, status_code=401, checked_at=time.time())
        return {"connected": False, "provider": detect_provider_name(settings.model_api_base_url), "model": settings.model_name, "latency_ms": None, "error": msg, "status_code": 401, "checked_at": time.time()}
    result = await model_client.test_connection(model_name=request.model_name if request else None)
    if result["connected"]:
        state.record_usage(result["usage"]["prompt_tokens"], result["usage"]["completion_tokens"])
        if state.last_error and ("Model" in state.last_error or "HTTP" in state.last_error or "timeout" in state.last_error.lower()):
            state.last_error = None
        await state.set_model_status(connected=True, provider=result["provider"], model=result["model"], latency_ms=result["latency_ms"], last_error=None, error_category=None, status_code=200, checked_at=result["checked_at"], last_response=result["response_preview"])
    else:
        await state.set_model_status(connected=False, provider=result["provider"], model=result["model"], latency_ms=result["latency_ms"], last_error=result["error"], error_category=result.get("error_category"), status_code=result["status_code"], checked_at=result["checked_at"])
    return result


@app.post("/api/ai/test-screen")
async def test_screen_understanding(request: ScreenTestRequest | None = None):
    if model_client is None:
        raise HTTPException(status_code=503, detail="MODEL_API_KEY is not configured")
    frame = await capture_once(state)
    result = await model_client.describe_screen(frame, question=request.question if request else None, model_name=request.model_name if request else None)
    if result["ok"]:
        state.record_usage(result["usage"]["prompt_tokens"], result["usage"]["completion_tokens"])
        await state.record_metric("screen_understanding_ms", result["latency_ms"], frame_id=frame.frame_id)
        await state.set_model_status(connected=True, model=result["model"], latency_ms=result["latency_ms"], last_error=None, status_code=200, checked_at=result["checked_at"], last_screen_test=result)
    return result


@app.post("/api/ai/test-streaming")
async def test_ai_streaming(request: ModelTestRequest | None = None):
    if model_client is None:
        raise HTTPException(status_code=503, detail="MODEL_API_KEY is not configured")
    frame = await capture_once(state)
    return await model_client.test_streaming(frame, model_name=request.model_name if request else None)


@app.post("/api/ai/test-planning")
async def test_ai_planning(request: ModelTestRequest | None = None):
    if model_client is None:
        raise HTTPException(status_code=503, detail="MODEL_API_KEY is not configured")
    return await model_client.test_task_planning(model_name=request.model_name if request else None)


@app.get("/api/providers/tinyfish/status")
async def get_tinyfish_status():
    return tinyfish_client.status()


@app.post("/api/providers/tinyfish/test")
async def test_tinyfish_connection():
    return await tinyfish_client.test_connection()


@app.post("/api/providers/tinyfish/run")
async def run_tinyfish_workflow(request: TinyFishRunRequest):
    async def _on_evt(evt: dict[str, Any]) -> None:
        await state.log(f"[TinyFish Cloud] {str(evt.get('message') or evt.get('type') or 'progress')[:160]}", component="tinyfish")
    return await tinyfish_client.run_automation_sse(request.url, request.goal, on_event=_on_evt)


# ── Centralized Multi-Provider AI & Optional Local Ollama ────────────────────

@app.get("/api/providers/status")
async def get_providers_status():
    raw = provider_manager.status()
    raw.pop("gemini_keys", None)
    return raw


@app.post("/api/providers/select")
async def select_provider(request: ProviderSelectRequest):
    try:
        updated = provider_manager.select_provider(
            request.provider_id,
            model_name=request.model_name,
            allow_paid_failover=request.allow_paid_failover,
        )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))
    preferences.update({
        "preferred_provider": request.provider_id,
        "allow_paid_failover": updated["allow_paid_failover"],
    })
    if request.model_name and model_client is not None and request.provider_id in {"gemini", "openai", "custom"}:
        model_client.set_model(request.model_name)
    audit.record("provider_selected", f"Active provider set to {request.provider_id}")
    return updated


@app.post("/api/providers/test/{provider_id}")
async def test_provider(provider_id: str):
    pid = provider_id.lower()
    if pid == "ollama":
        res = await ollama_client.probe(timeout=4.0)
        if res.get("connected"):
            provider_manager.record_success("ollama")
        else:
            provider_manager.record_failure("ollama", res.get("last_error") or "Ollama unavailable")
        return res
    if pid in {"gemini", "openai", "custom"}:
        if model_client is None:
            provider_manager.record_failure(pid, "API key not configured", status_code=401)
            return {"connected": False, "error": "MODEL_API_KEY is not configured."}
        res = await model_client.test_connection()
        if res.get("connected"):
            provider_manager.record_success(pid)
        else:
            provider_manager.record_failure(pid, res.get("error") or "Failed", status_code=res.get("status_code"))
        return res
    raise HTTPException(status_code=404, detail=f"Unknown provider '{provider_id}'")


@app.get("/api/ollama/models")
async def get_ollama_models():
    return await ollama_client.probe(timeout=4.0)


@app.get("/api/audio/devices")
async def get_audio_devices():
    return await asyncio.to_thread(list_input_devices)


@app.get("/api/audio/voices")
async def get_audio_voices():
    voices = await asyncio.to_thread(list_tts_voices)
    return {"voices": voices, "selected": local_tts.voice_name}


@app.post("/api/audio/settings")
async def update_voice_settings(request: VoiceSettingsRequest):
    updates: dict[str, Any] = {}
    if request.wake_ack_phrase is not None:
        state.wake_ack_phrase = request.wake_ack_phrase.strip()[:60] or "Hmm?"
        updates["wake_ack_phrase"] = state.wake_ack_phrase
    if request.sound_effects_enabled is not None:
        state.sound_effects_enabled = bool(request.sound_effects_enabled)
        local_tts.sound_effects = state.sound_effects_enabled
        updates["sound_effects_enabled"] = state.sound_effects_enabled
    if request.tts_voice is not None:
        state.tts_voice = request.tts_voice.strip()[:120]
        local_tts.voice_name = state.tts_voice
        updates["tts_voice"] = state.tts_voice
    if request.follow_up_window_seconds is not None:
        state.conversation.follow_up_window_seconds = float(request.follow_up_window_seconds)
        updates["follow_up_window_seconds"] = state.conversation.follow_up_window_seconds
    if updates:
        preferences.update(updates)
    snapshot = state.awareness_snapshot()
    await state.events.publish("awareness", snapshot)
    return {"ok": True, "awareness": snapshot}


@app.get("/api/telemetry/latency")
async def get_latency_telemetry():
    return {
        "stages": state.latency.snapshot(),
        "awareness": state.awareness_snapshot(),
        "counters": {
            "actions_executed": state.actions_executed,
            "stale_actions_rejected": state.stale_actions_rejected,
            "stale_frames_rejected": state.stale_frames_rejected,
            "cancelled_inferences": state.cancelled_inferences,
            "barge_ins_detected": state.barge_ins_detected,
            "duplicate_frames_skipped": state.duplicate_frames_skipped,
        },
        "measured_at": time.time(),
    }


@app.post("/api/audio/permission")
async def set_audio_permission(request: AudioPermissionRequest):
    state.mic_permission_granted = request.granted
    if not request.granted:
        state.mic_enabled = False
        state.mic_state = "permission_needed"
    else:
        state.mic_muted = False
        state.mic_enabled = True
        state.mic_state = "starting"
    preferences.update({
        "mic_permission_granted": request.granted,
        "mic_muted": state.mic_muted,
        "voice_mode": "continuous" if request.granted else "off",
    })
    audit.record("mic_permission", f"Microphone permission {'granted' if request.granted else 'revoked'}", risk="medium")
    snapshot = state.awareness_snapshot()
    await state.events.publish("awareness", snapshot)
    return {"ok": True, "awareness": snapshot}


@app.post("/api/mode/offline")
async def set_offline_mode(request: OfflineModeRequest):
    state.offline_mode = request.enabled
    preferences.update({"offline_mode": request.enabled})
    audit.record("offline_mode", f"Offline mode set to {request.enabled}", risk="low")
    await state.log(
        "Offline mode enabled — cloud AI calls paused; local Windows operations remain active"
        if request.enabled else "Offline mode disabled — hybrid local-first + cloud fallback active",
        component="control",
    )
    snapshot = state.awareness_snapshot()
    await state.events.publish("awareness", snapshot)
    return {"ok": True, "offline_mode": state.offline_mode, "awareness": snapshot}


@app.post("/api/audio/mute")
async def set_audio_mute(request: AudioMuteRequest):
    state.mic_muted = request.muted
    state.mic_enabled = state.mic_permission_granted and not request.muted
    state.mic_state = "muted" if request.muted else ("listening" if state.mic_enabled else "permission_needed")
    if request.muted:
        state.mic_level = 0.0
    preferences.update({"mic_muted": request.muted})
    audit.record("mic_mute", f"Microphone {'muted' if request.muted else 'unmuted'}")
    snapshot = state.awareness_snapshot()
    await state.events.publish("awareness", snapshot)
    return {"ok": True, "awareness": snapshot}


# ── Voice, TTS, Perception & Tasks ───────────────────────────────────────────

@app.post("/api/perception/toggle")
async def toggle_perception(request: PerceptionToggleRequest):
    if request.observation_enabled is not None:
        state.observation_enabled = request.observation_enabled
        if not request.observation_enabled:
            state.preview_enabled = False
    if request.preview_enabled is not None:
        state.preview_enabled = request.preview_enabled and state.observation_enabled
    snapshot = state.awareness_snapshot()
    await state.events.publish("awareness", snapshot)
    await state.log(
        f"Screen observation {'active' if state.observation_enabled else 'stopped'} · preview {'LIVE' if state.preview_enabled else 'hidden'}",
        component="perception",
    )
    # Push one immediate real frame when live preview is turned on so the UI never waits.
    if state.observation_enabled and state.preview_enabled:
        try:
            frame = await capture_once(state)
            active = state.active_app or {}
            await state.events.publish("screen", {
                "frame_id": frame.frame_id,
                "captured_at": frame.captured_at,
                "width": frame.width,
                "height": frame.height,
                "jpeg_base64": base64.b64encode(frame.jpeg).decode("ascii"),
                "change_score": round(state.last_change_score, 2),
                "window_title": str(active.get("title") or ""),
                "app_name": str(active.get("app_name") or ""),
            })
        except Exception as exc:
            await state.log(f"Screen preview capture error: {exc}", level="error", component="perception")
    return {"ok": True, "awareness": snapshot}


@app.get("/api/perception/frame")
async def get_latest_preview_frame():
    """Return the latest captured desktop frame as JSON when preview is enabled (never persisted)."""
    if not state.observation_enabled or not state.preview_enabled:
        return {"ok": False, "reason": "Live preview is paused or stopped."}
    frame = state.latest_frame or await capture_once(state)
    active = state.active_app or {}
    return {
        "ok": True,
        "frame_id": frame.frame_id,
        "captured_at": frame.captured_at,
        "width": frame.width,
        "height": frame.height,
        "jpeg_base64": base64.b64encode(frame.jpeg).decode("ascii"),
        "change_score": round(state.last_change_score, 2),
        "window_title": str(active.get("title") or ""),
        "app_name": str(active.get("app_name") or ""),
    }


@app.post("/api/audio/control")
async def control_audio(request: AudioControlRequest):
    if request.mic_enabled is not None:
        state.mic_enabled = request.mic_enabled
        preferences.update({"voice_mode": "one_click" if request.mic_enabled else "off"})
    if request.push_to_talk is not None:
        state.push_to_talk_active = request.push_to_talk
    if request.wake_word_enabled is not None:
        state.wake_word_enabled = request.wake_word_enabled
        preferences.update({"voice_mode": "wake_word" if request.wake_word_enabled else ("one_click" if state.mic_enabled else "off")})
    if request.wake_word_phrase is not None:
        state.wake_word_phrase = request.wake_word_phrase.strip()[:40] or "hey orbit"
        preferences.update({"wake_word_phrase": state.wake_word_phrase})
    snapshot = state.awareness_snapshot()
    await state.events.publish("awareness", snapshot)
    return {"ok": True, "awareness": snapshot}


@app.post("/api/audio/tts")
async def control_tts(request: TtsControlRequest):
    local_tts.enabled = request.enabled
    preferences.update({"tts_enabled": request.enabled})
    if not request.enabled:
        local_tts.stop()
    return {"ok": True, "tts_enabled": local_tts.enabled}


@app.post("/api/tasks")
async def create_task(request: TaskCreateRequest):
    try:
        doc = await task_engine.start_task(request.instruction, source="text")
        return {"ok": True, "task": doc}
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))


@app.post("/api/tasks/{task_id}/cancel")
async def cancel_task(task_id: str):
    if state.current_task and state.current_task.get("task_id") == task_id:
        ok = await task_engine.cancel_current()
        return {"ok": ok}
    raise HTTPException(status_code=404, detail="Active task not found")


@app.get("/api/tasks/history")
async def get_task_history():
    return {"items": list(state.task_history)}


# ── Legacy /api/apps + folder/file helpers ───────────────────────────────────

@app.get("/api/apps")
async def get_apps():
    active = await asyncio.to_thread(get_active_window_info)
    if active:
        state.active_app = active
    return {
        "active_app": active,
        "open_windows": await asyncio.to_thread(list_open_windows, 30),
        "permissions": list(load_app_permissions().values()),
        "capabilities": automation_capabilities(),
        "discovery_summary": discovery.summary(),
    }


@app.post("/api/apps/permissions")
async def update_app_permission(request: AppPermissionRequest):
    updated = save_app_permission(request.app_id, request.allowed, request.risk_tier, request.display_name)
    audit.record("permission_change", f"{updated['display_name']} -> {'allowed' if updated['allowed'] else 'blocked'}", risk="medium")
    return {"ok": True, "permission": updated}


@app.post("/api/apps/inspect")
async def inspect_active_app_ui():
    return await asyncio.to_thread(inspect_active_ui_elements, 40, 8.0)


@app.post("/api/apps/open-folder")
async def api_open_folder(request: FolderOpenRequest):
    return await asyncio.to_thread(open_known_folder, request.folder)


@app.post("/api/apps/open-file")
async def api_open_file(request: FileOpenRequest):
    return await asyncio.to_thread(open_user_file, request.path)


# ── Benchmark ────────────────────────────────────────────────────────────────

@app.post("/api/benchmark/pipeline")
async def run_local_pipeline_benchmark(request: PipelineBenchmarkRequest):
    """Controlled Concurrent vs Sequential benchmark (runs offline; zero API key required)."""
    report = await run_pipeline_benchmark(
        repeats=request.repeats,
        simulated_inference_ms=request.simulated_inference_ms,
        use_real_capture=request.use_real_capture,
    )
    audit.record(
        "pipeline_benchmark",
        f"Concurrent vs Sequential ({report['total_scenarios']} scenarios, median delta={report['median_time_reduction_percent']}%)",
        risk="low",
    )
    return report


@app.post("/api/benchmark/run")
async def run_benchmark(request: BenchmarkRequest):
    if model_client is None:
        raise HTTPException(status_code=503, detail="MODEL_API_KEY is not configured")
    frame = await capture_once(state)
    original_model = model_client.model_name
    if request.model_name:
        model_client.set_model(request.model_name)

    seq_times: list[float] = []
    stream_times: list[float] = []
    seq_ok = 0
    stream_ok = 0
    prompt_tokens = 0
    completion_tokens = 0
    errors: list[str] = []
    samples: list[dict[str, Any]] = []
    try:
        for i in range(request.repeats):
            modes = ["sequential", "streaming"] if i % 2 == 0 else ["streaming", "sequential"]
            row: dict[str, Any] = {"sample": i + 1}
            for mode in modes:
                try:
                    if mode == "sequential":
                        res = await model_client.complete_action_with_meta(frame, request.instruction, state.active_app)
                        seq_times.append(res.total_ms)
                        seq_ok += int(res.error is None)
                        prompt_tokens += res.usage.prompt_tokens
                        completion_tokens += res.usage.completion_tokens
                        row["sequential"] = {"ms": round(res.total_ms, 1), "error": res.error}
                    else:
                        res = await model_client.stream_action_with_meta(frame, request.instruction, state.active_app)
                        measured = res.first_action_ms if res.first_action_ms is not None else res.total_ms
                        stream_times.append(measured)
                        stream_ok += int(res.error is None)
                        prompt_tokens += res.usage.prompt_tokens
                        completion_tokens += res.usage.completion_tokens
                        row["streaming"] = {"first_action_ms": round(measured, 1), "total_ms": round(res.total_ms, 1), "error": res.error}
                except Exception as exc:
                    _code, msg = classify_model_error(exc)
                    errors.append(f"sample {i + 1} {mode}: {msg}")
                    row[mode] = {"error": msg}
            samples.append(row)
    finally:
        if request.model_name:
            model_client.set_model(original_model)

    state.record_usage(prompt_tokens, completion_tokens)

    def summarize(values: list[float], ok_count: int) -> dict[str, Any]:
        return {
            "samples": len(values),
            "median_ms": round(statistics.median(values), 1) if values else None,
            "mean_ms": round(statistics.mean(values), 1) if values else None,
            "p95_ms": percentile(values, 0.95),
            "p99_ms": percentile(values, 0.99),
            "success_rate": round(ok_count / max(1, request.repeats) * 100.0, 1),
        }

    seq_s = summarize(seq_times, seq_ok)
    str_s = summarize(stream_times, stream_ok)
    reduction = round((seq_s["median_ms"] - str_s["median_ms"]) / seq_s["median_ms"] * 100.0, 1) if seq_s["median_ms"] and str_s["median_ms"] is not None else None
    return {
        "model": request.model_name or model_client.model_name,
        "provider": model_client.provider_name,
        "instruction": request.instruction,
        "repeats": request.repeats,
        "screen": {"width": frame.width, "height": frame.height},
        "sequential": seq_s,
        "streaming": str_s,
        "median_time_reduction_percent": reduction,
        "tokens": {"prompt_tokens": prompt_tokens, "completion_tokens": completion_tokens, "total_tokens": prompt_tokens + completion_tokens},
        "stale_actions_rejected": state.stale_actions_rejected,
        "samples": samples,
        "errors": errors,
        "ran_at": time.time(),
    }


@app.websocket("/ws")
async def websocket_endpoint(websocket: WebSocket):
    await events.connect(websocket)
    try:
        await websocket.send_json({"event": "status", "data": await state.status()})
        while True:
            await websocket.receive_text()
    except (WebSocketDisconnect, Exception):
        await events.disconnect(websocket)


# ── Production static SPA serving (single-process Windows client delivery!) ──

FRONTEND_DIST = BACKEND_DIR.parent / "frontend" / "dist"
if FRONTEND_DIST.exists():
    assets_dir = FRONTEND_DIST / "assets"
    if assets_dir.exists():
        app.mount("/assets", StaticFiles(directory=str(assets_dir)), name="assets")

    @app.get("/favicon.ico")
    async def serve_favicon():
        ico = BACKEND_DIR.parent / "assets" / "ORBIT.ico"
        if ico.exists():
            return FileResponse(str(ico), media_type="image/x-icon")
        raise HTTPException(status_code=404, detail="Favicon not found")

    @app.get("/")
    async def serve_spa_index():
        return FileResponse(str(FRONTEND_DIST / "index.html"))
