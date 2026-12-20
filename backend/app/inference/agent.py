import asyncio
import time
import uuid
from dataclasses import dataclass
from typing import Any
from app.config import settings
from app.core.state import RuntimeState, FrameSnapshot
from app.inference.action_parser import validate_action_payload
from app.inference.model_client import ModelClient, classify_model_error


@dataclass(slots=True)
class ActionCommand:
    action_id: str
    action_type: str
    source_frame_id: int
    intent_version: int
    created_at: float
    confidence: float
    x: float | None = None
    y: float | None = None
    text: str = ""
    key: str = ""
    keys: tuple[str, ...] = ()
    amount: int = 0
    target: str = ""
    reason: str = ""
    raw: dict[str, Any] | None = None

    @classmethod
    def from_model(cls, payload: dict, frame: FrameSnapshot, intent_version: int) -> "ActionCommand | None":
        validated, err = validate_action_payload(payload)
        if err or validated is None:
            return None
        action_type = validated["type"]
        return cls(
            action_id=str(uuid.uuid4()),
            action_type=action_type,
            source_frame_id=frame.frame_id,
            intent_version=intent_version,
            created_at=time.time(),
            confidence=float(validated["confidence"]),
            x=validated.get("x"),
            y=validated.get("y"),
            text=str(validated.get("text", ""))[: settings.max_type_text_chars],
            key=str(validated.get("key", "")).lower(),
            keys=tuple(validated.get("keys", ())),
            amount=int(validated.get("amount", 0)),
            target=str(validated.get("target", ""))[:120],
            reason=str(validated.get("reason", ""))[:240],
            raw=validated,
        )

    def public(self) -> dict[str, Any]:
        return {
            "action_id": self.action_id,
            "type": self.action_type,
            "frame_id": self.source_frame_id,
            "intent_version": self.intent_version,
            "confidence": round(self.confidence, 3),
            "x": self.x,
            "y": self.y,
            "text": self.text,
            "key": self.key,
            "keys": list(self.keys),
            "amount": self.amount,
            "target": self.target,
            "reason": self.reason,
            "created_at": self.created_at,
        }


async def inference_loop(
    state: RuntimeState,
    action_queue: asyncio.Queue[ActionCommand],
    get_model: Any,
) -> None:
    """Concurrent streaming multimodal inference loop.

    `get_model` may be a ModelClient instance or a zero-arg callable returning the
    current active ModelClient (allowing runtime model switching without restart).
    """
    last_frame_id = -1
    last_intent_version = -1
    last_call_at = 0.0
    await state.log("Multimodal inference loop ready", component="inference")

    while state.running:
        try:
            await asyncio.wait_for(state.inference_event.wait(), timeout=0.5)
        except asyncio.TimeoutError:
            continue
        state.inference_event.clear()
        if state.paused or state.offline_mode or not state.intent_requires_vision:
            continue
        model: ModelClient | None = get_model() if callable(get_model) else get_model
        if model is None:
            await state.log("Inference skipped: model provider is not configured", level="warning", component="inference")
            continue

        await asyncio.sleep(settings.inference_debounce_seconds)
        minimum_wait = settings.inference_min_interval_seconds - (time.monotonic() - last_call_at)
        if minimum_wait > 0:
            await asyncio.sleep(minimum_wait)

        # Clear before snapshotting current intent so any newer instruction cancels this run.
        state.intent_event.clear()
        frame, intent, revision = await state.snapshot()
        if frame is None or not intent.text:
            continue
        if frame.frame_id == last_frame_id and intent.version == last_intent_version:
            continue

        last_call_at = time.monotonic()
        if frame.captured_mono:
            await state.record_metric("screen_to_inference_ms", max(0.0, (time.perf_counter() - frame.captured_mono) * 1000.0))
        await state.set_phase("processing")
        await state.log(
            f"Inference started ({model.model_name})",
            component="inference",
            frame_id=frame.frame_id,
            intent_version=intent.version,
        )

        async def run_generation() -> None:
            t_inf_start = time.perf_counter()
            result = await model.stream_action_with_pool(frame, intent.text, state.active_app)
            state.record_usage(result.usage.prompt_tokens, result.usage.completion_tokens)

            # Never contaminate latency telemetry with failed/errored model calls.
            if result.error:
                await state.set_model_status(
                    connected=False,
                    model=model.model_name,
                    latency_ms=None,
                    last_error=result.error,
                    checked_at=time.time(),
                    compatibility_notes=result.compatibility_notes,
                )
                await state.log(f"Model response rejected: {result.error}", level="warning", component="inference")
                return

            await state.record_metric("inference_start_ms", max(0.0, (time.perf_counter() - t_inf_start) * 1000.0 - result.total_ms))
            if result.first_token_ms is not None:
                await state.record_metric("first_model_token_ms", result.first_token_ms, frame_id=frame.frame_id)
            await state.record_metric("command_completion_ms", result.total_ms, frame_id=frame.frame_id)
            if result.usage.total_tokens:
                await state.record_metric("tokens_used", result.usage.total_tokens, frame_id=frame.frame_id)
            await state.set_model_status(
                connected=True,
                model=model.model_name,
                latency_ms=round(result.total_ms, 1),
                last_error=None,
                status_code=200,
                checked_at=time.time(),
                last_response=result.say or ("Action proposed" if result.action else "No action needed"),
                compatibility_notes=result.compatibility_notes,
            )
            state.last_error = None

            if result.action is None:
                msg = result.say or ("Task complete — no further action needed" if result.done else "No executable action returned")
                await state.log(msg, component="inference", done=result.done)
                return

            command = ActionCommand.from_model(result.action, frame, intent.version)
            if command is None:
                await state.log("Model action failed strict validation", level="warning", component="inference")
                return

            # Final intent check before enqueuing so stale actions never enter execution.
            _cur_frame, cur_intent, _cur_rev = await state.snapshot()
            if cur_intent.version != intent.version:
                state.stale_actions_rejected += 1
                await state.log("Discarded stale model action before queue", level="warning", component="inference")
                return

            if result.first_action_ms is not None:
                await state.record_metric("time_to_first_action_ms", result.first_action_ms, frame_id=frame.frame_id)
            await state.log("Action streamed and queued", component="inference", action=command.public())
            await action_queue.put(command)

        generation_task = asyncio.create_task(run_generation())
        intent_task = asyncio.create_task(state.intent_event.wait())
        done, _pending = await asyncio.wait(
            {generation_task, intent_task},
            return_when=asyncio.FIRST_COMPLETED,
        )
        if intent_task in done:
            generation_task.cancel()
            try:
                await generation_task
            except (asyncio.CancelledError, Exception):
                pass
            state.stale_actions_rejected += 1
            state.cancelled_inferences += 1
            await state.mark_interrupted(duration_s=1.5, reason="New instruction superseded in-flight inference")
            await state.log("Cancelled stale inference after a new instruction", level="warning", component="inference")
        else:
            intent_task.cancel()
            try:
                await intent_task
            except asyncio.CancelledError:
                pass
            try:
                await generation_task
            except Exception as exc:
                code, safe_msg = classify_model_error(exc)
                state.last_error = f"Model inference: {safe_msg}"
                await state.set_model_status(
                    connected=False,
                    model=model.model_name,
                    last_error=safe_msg,
                    status_code=code,
                    checked_at=time.time(),
                )
                await state.log(state.last_error, level="error", component="inference")
                await state.set_phase("error")

        last_frame_id = frame.frame_id
        last_intent_version = intent.version
        if not state.paused and state.running:
            await state.set_phase("idle")
        if state.inference_event.is_set():
            continue
        latest_frame, latest_intent, latest_revision = await state.snapshot()
        if latest_frame and (latest_revision != revision or latest_intent.version != intent.version):
            state.inference_event.set()
