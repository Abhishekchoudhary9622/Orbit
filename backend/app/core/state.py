import asyncio
import json
import time
from collections import deque
from dataclasses import dataclass
from pathlib import Path
from typing import Any
from PIL import Image
from app.audio.wake_engine import ConversationState, ConversationTracker
from app.config import settings
from .events import EventHub
from .latency import LatencyTracker


@dataclass(slots=True)
class FrameSnapshot:
    frame_id: int
    captured_at: float
    width: int
    height: int
    jpeg: bytes
    image: Image.Image
    captured_mono: float = 0.0
    window_hwnd: int | None = None
    window_title: str = ""


@dataclass(slots=True)
class IntentSnapshot:
    text: str
    version: int
    updated_at: float


class RuntimeState:
    def __init__(self, events: EventHub) -> None:
        self.events = events
        self._lock = asyncio.Lock()
        self.latest_frame: FrameSnapshot | None = None
        # Bounded ring keeps memory lean while retaining recent frames for region-diff validation.
        self.frames: deque[FrameSnapshot] = deque(maxlen=12)
        self.latency = LatencyTracker(window_size=120)
        self.intent = IntentSnapshot("", 0, 0.0)
        self.intent_requires_vision = False
        self.frame_revision = 0
        self.inference_event = asyncio.Event()
        self.intent_event = asyncio.Event()
        self.running = True
        self.paused = True
        self.safe_auto_clicks = settings.allow_safe_auto_clicks

        # Privacy & resource-efficiency toggles
        self.observation_enabled = settings.screen_observation_enabled
        self.preview_enabled = settings.screen_preview_enabled
        self.mic_enabled = settings.mic_enabled_on_startup
        self.mic_permission_granted = False
        self.mic_muted = False
        self.offline_mode = False
        self.push_to_talk_active = False
        self.wake_word_enabled = settings.wake_word_enabled
        self.wake_word_phrase = settings.wake_word_phrase
        self.wake_ack_phrase = "Hmm?"
        self.sound_effects_enabled = True
        self.tts_voice = ""
        self.conversation = ConversationTracker()
        self.mic_state = "off"  # off | standby | listening | transcribing | error
        self.mic_level = 0.0

        # System awareness metadata (no screenshots persisted)
        self.active_app: dict[str, Any] | None = None
        self.last_observation_at: float | None = None
        self.last_change_score = 0.0
        self.duplicate_frames_skipped = 0
        self.stale_actions_rejected = 0
        self.stale_frames_rejected = 0
        self.cancelled_inferences = 0
        self.barge_ins_detected = 0
        self.last_capture_ms = 0.0
        self.last_change_detect_ms = 0.0
        self.observed_fps = 0.0
        self.interrupted_until = 0.0
        self.actions_executed = 0
        self.total_prompt_tokens = 0
        self.total_completion_tokens = 0
        self.agent_phase = "paused"  # idle | observing | listening | understanding | processing | planning | executing | verifying | interrupted | awaiting_approval | paused | stopped | error

        # Model connection & diagnostic status (never contains API keys)
        self.model_status: dict[str, Any] = {
            "connected": False,
            "provider": "Google Gemini" if "googleapis.com" in settings.model_api_base_url else "OpenAI-Compatible",
            "model": settings.model_name,
            "configured_model": settings.model_name,
            "latency_ms": None,
            "last_error": None,
            "status_code": None,
            "checked_at": None,
            "last_response": None,
            "last_screen_test": None,
            "compatibility_notes": [],
        }

        # Task engine state + local metadata-only history
        self.current_task: dict[str, Any] | None = None
        self._history_path = Path(settings.data_dir) / "activity_history.json"
        self.task_history: deque[dict[str, Any]] = deque(maxlen=50)
        self._load_history()

        self.metrics: deque[dict[str, Any]] = deque(maxlen=500)
        self.last_action: dict[str, Any] | None = None
        self.last_error: str | None = None
        self.started_at = time.time()

    def _load_history(self) -> None:
        try:
            if self._history_path.exists():
                data = json.loads(self._history_path.read_text(encoding="utf-8"))
                if isinstance(data, list):
                    for item in data[-50:]:
                        if isinstance(item, dict):
                            self.task_history.append(item)
        except Exception:
            pass

    def _save_history(self) -> None:
        try:
            self._history_path.parent.mkdir(parents=True, exist_ok=True)
            self._history_path.write_text(
                json.dumps(list(self.task_history)[-50:], indent=2),
                encoding="utf-8",
            )
        except Exception:
            pass

    async def record_task_history(self, entry: dict[str, Any]) -> None:
        # Strip any large/binary fields just in case; metadata only!
        safe = {
            "task_id": entry.get("task_id"),
            "instruction": str(entry.get("instruction", ""))[:300],
            "goal": str(entry.get("goal", ""))[:300],
            "status": entry.get("status"),
            "steps_total": len(entry.get("steps", [])),
            "steps_completed": sum(1 for s in entry.get("steps", []) if s.get("status") == "completed"),
            "summary": str(entry.get("summary", ""))[:400],
            "error": entry.get("error"),
            "started_at": entry.get("started_at"),
            "finished_at": entry.get("finished_at", time.time()),
            "duration_ms": entry.get("duration_ms"),
        }
        async with self._lock:
            self.task_history.appendleft(safe)
            self._save_history()
        await self.events.publish("task_history_updated", {"item": safe})

    def record_usage(self, prompt_tokens: int = 0, completion_tokens: int = 0) -> None:
        self.total_prompt_tokens += max(0, int(prompt_tokens or 0))
        self.total_completion_tokens += max(0, int(completion_tokens or 0))

    async def set_model_status(self, **updates: Any) -> dict[str, Any]:
        async with self._lock:
            self.model_status.update(updates)
            snapshot = dict(self.model_status)
        await self.events.publish("model_status", snapshot)
        return snapshot

    async def set_phase(self, phase: str) -> None:
        if self.agent_phase != phase:
            self.agent_phase = phase
            await self.events.publish("awareness", self.awareness_snapshot())

    async def set_conversation_state(self, next_state: ConversationState) -> None:
        if self.conversation.transition(next_state):
            await self.events.publish("awareness", self.awareness_snapshot())

    def awareness_snapshot(self) -> dict[str, Any]:
        return {
            "observation_enabled": self.observation_enabled,
            "preview_enabled": self.preview_enabled,
            "mic_enabled": self.mic_enabled,
            "mic_permission_granted": self.mic_permission_granted,
            "mic_muted": self.mic_muted,
            "offline_mode": self.offline_mode,
            "push_to_talk_active": self.push_to_talk_active,
            "wake_word_enabled": self.wake_word_enabled,
            "wake_word_phrase": self.wake_word_phrase,
            "wake_ack_phrase": self.wake_ack_phrase,
            "sound_effects_enabled": self.sound_effects_enabled,
            "tts_voice": self.tts_voice,
            **self.conversation.snapshot(),
            "mic_state": self.mic_state,
            "mic_level": round(self.mic_level, 4),
            "active_app": self.active_app,
            "last_observation_at": self.last_observation_at,
            "last_change_score": round(self.last_change_score, 2),
            "duplicate_frames_skipped": self.duplicate_frames_skipped,
            "last_capture_ms": round(self.last_capture_ms, 2),
            "last_change_detect_ms": round(self.last_change_detect_ms, 2),
            "observed_fps": round(self.observed_fps, 2),
            "cancelled_inferences": self.cancelled_inferences,
            "barge_ins_detected": self.barge_ins_detected,
            "interrupted": time.monotonic() < self.interrupted_until,
            "agent_phase": self.agent_phase,
        }

    async def mark_interrupted(self, duration_s: float = 2.0, reason: str = "") -> None:
        self.interrupted_until = time.monotonic() + max(0.5, duration_s)
        self.agent_phase = "interrupted"
        await self.events.publish("awareness", self.awareness_snapshot())
        if reason:
            await self.log(f"Interrupted: {reason}", level="warning", component="control")

    async def update_frame(self, frame: FrameSnapshot, changed: bool, change_score: float = 0.0) -> None:
        async with self._lock:
            self.latest_frame = frame
            self.frames.append(frame)
            self.last_observation_at = frame.captured_at
            self.last_change_score = change_score
            if changed:
                self.frame_revision += 1
                # Only wake vision inference when the active intent genuinely requires visual reasoning.
                if self.intent_requires_vision:
                    self.inference_event.set()
            else:
                self.duplicate_frames_skipped += 1

    async def update_intent(self, text: str, force: bool = False, trigger_inference: bool = True) -> bool:
        cleaned = " ".join((text or "").strip().split())
        if len(cleaned) < 2:
            return False
        async with self._lock:
            if not force and cleaned.casefold() == self.intent.text.casefold():
                return False
            self.intent = IntentSnapshot(cleaned, self.intent.version + 1, time.time())
            self.intent_requires_vision = bool(trigger_inference)
            self.intent_event.set()
            if trigger_inference:
                self.inference_event.set()
            snapshot = self.intent
        await self.events.publish("transcript", {
            "text": snapshot.text,
            "version": snapshot.version,
            "updated_at": snapshot.updated_at,
        })
        return True

    async def snapshot(self) -> tuple[FrameSnapshot | None, IntentSnapshot, int]:
        async with self._lock:
            return self.latest_frame, self.intent, self.frame_revision

    async def get_frame(self, frame_id: int) -> FrameSnapshot | None:
        async with self._lock:
            for frame in reversed(self.frames):
                if frame.frame_id == frame_id:
                    return frame
        return None

    async def record_metric(self, name: str, value: float, **extra: Any) -> None:
        self.latency.record(name, value)
        item = {"name": name, "value": round(float(value), 2), "at": time.time(), **extra}
        self.metrics.append(item)
        await self.events.publish("metric", item)

    async def log(self, message: str, level: str = "info", **extra: Any) -> None:
        await self.events.publish("log", {
            "message": message,
            "level": level,
            "at": time.time(),
            **extra,
        })

    async def status(self) -> dict[str, Any]:
        async with self._lock:
            frame = self.latest_frame
            intent = self.intent
            frame_revision = self.frame_revision
            model_status = dict(self.model_status)
            current_task = dict(self.current_task) if self.current_task else None
            history = list(self.task_history)[:20]
        recent = list(self.metrics)[-100:]
        return {
            "running": self.running,
            "paused": self.paused,
            "safe_auto_clicks": self.safe_auto_clicks,
            "frame_id": frame.frame_id if frame else None,
            "screen_width": frame.width if frame else None,
            "screen_height": frame.height if frame else None,
            "frame_revision": frame_revision,
            "intent": intent.text,
            "intent_version": intent.version,
            "last_action": self.last_action,
            "last_error": self.last_error,
            "metrics": recent,
            "awareness": self.awareness_snapshot(),
            "model_status": model_status,
            "current_task": current_task,
            "task_history": history,
            "counters": {
                "actions_executed": self.actions_executed,
                "stale_actions_rejected": self.stale_actions_rejected,
                "stale_frames_rejected": self.stale_frames_rejected,
                "cancelled_inferences": self.cancelled_inferences,
                "barge_ins_detected": self.barge_ins_detected,
                "duplicate_frames_skipped": self.duplicate_frames_skipped,
                "prompt_tokens": self.total_prompt_tokens,
                "completion_tokens": self.total_completion_tokens,
                "total_tokens": self.total_prompt_tokens + self.total_completion_tokens,
            },
            "latency_stages": self.latency.snapshot(),
        }
