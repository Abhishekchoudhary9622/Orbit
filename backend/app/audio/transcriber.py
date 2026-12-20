import asyncio
import re
import time
from typing import Awaitable, Callable
import numpy as np
try:
    from faster_whisper import WhisperModel
except (ImportError, OSError):
    WhisperModel = None
from app.config import settings
from app.core.state import RuntimeState
from app.audio.tts import LocalTTS
from app.audio.wake_engine import ConversationState, match_wake_phrase
from app.routing.router import CANCEL_PHRASES
from .capture import AudioCapture

# Common Faster-Whisper silence / ambient room-noise hallucinations to discard safely.
_HALLUCINATION_PHRASES = frozenset({
    "thank you",
    "thanks for watching",
    "thank you for watching",
    "thank you for your attention",
    "you know",
    "okay",
    "alright",
    "yeah",
    "hmm",
    "uh",
    "um",
    "bye",
    "subscribe",
    "please subscribe",
    "i speak a lot",
})


def is_noise_or_hallucination(text: str) -> bool:
    """Return True for empty, repetitive punctuation, filler, or classic Whisper silence hallucinations."""
    cleaned = " ".join((text or "").strip().split())
    if not cleaned:
        return True
    lower = cleaned.casefold().strip(" .,!?;:-'\"")
    if not lower:
        return True
    if lower in CANCEL_PHRASES:
        return False
    if lower in _HALLUCINATION_PHRASES:
        return True
    # Drop repetitive dots/dashes/character loops (e.g., ". . . . . .")
    if re.search(r"(\.\s*){4,}", cleaned):
        return True
    # Drop non-command single filler words
    words = [w for w in re.split(r"\s+", lower) if w]
    if len(words) < 2 and lower not in {"help", "pause", "resume", "mute", "unmute"}:
        return True
    return False


class NoiseFloorTracker:
    """Adaptive background noise-floor estimator so fan/room tone doesn't trip VAD."""

    def __init__(self, base_min_rms: float) -> None:
        self.base_min_rms = max(0.008, float(base_min_rms))
        self.floor = self.base_min_rms * 0.6

    def update(self, rms: float, speech_active: bool) -> float:
        if not speech_active and rms < self.threshold() * 1.1:
            # Slow EMA during non-speech tracks ambient room hum smoothly.
            self.floor = self.floor * 0.96 + rms * 0.04
        return self.threshold()

    def threshold(self) -> float:
        return max(self.base_min_rms, self.floor * 2.6)


class LocalTranscriber:
    def __init__(self) -> None:
        self.model: WhisperModel | None = None

    def _transcribe_sync(self, audio: np.ndarray) -> str:
        if WhisperModel is None:
            raise RuntimeError("Faster-Whisper is unavailable on this host.")
        if self.model is None:
            self.model = WhisperModel(
                settings.whisper_model,
                device=settings.whisper_device,
                compute_type=settings.whisper_compute_type,
            )
        segments, _info = self.model.transcribe(
            audio,
            language="en",
            beam_size=1,
            vad_filter=True,
            condition_on_previous_text=False,
            no_speech_threshold=0.6,
        )
        kept = []
        for segment in segments:
            no_speech = float(getattr(segment, "no_speech_prob", 0.0) or 0.0)
            avg_logprob = float(getattr(segment, "avg_logprob", 0.0) or 0.0)
            if no_speech > 0.6 or avg_logprob < -1.0:
                continue
            txt = segment.text.strip()
            if txt:
                kept.append(txt)
        return " ".join(kept).strip()

    async def transcribe(self, audio: np.ndarray) -> str:
        return await asyncio.to_thread(self._transcribe_sync, audio)


def _strip_wake_word(text: str, phrase: str) -> str | None:
    lower = text.casefold()
    target = (phrase or "").strip().casefold()
    if not target:
        return text
    idx = lower.find(target)
    if idx == -1:
        return None
    stripped = text[idx + len(target):].lstrip(" ,.:;-!?").strip()
    return stripped or None


async def microphone_listen_loop(
    state: RuntimeState,
    on_final_command: Callable[[str], Awaitable[None]] | None = None,
    on_barge_in: Callable[[], Awaitable[None]] | None = None,
    is_tts_speaking: Callable[[], bool] | None = None,
    tts: LocalTTS | None = None,
) -> None:
    """Siri-style continuous voice pipeline with local wake-word, acknowledgment, follow-up window & barge-in.

    Single sounddevice stream only; zero cloud audio transmission; stops completely when muted.
    """
    capture = AudioCapture()
    transcriber = LocalTranscriber()
    noise_floor = NoiseFloorTracker(settings.audio_min_rms)
    blocks: list[np.ndarray] = []
    buffered_samples = 0
    utterance_active = False
    speech_blocks_streak = 0
    barge_in_sent = False
    last_voice_at = 0.0
    last_transcribed_at = 0.0
    last_partial = ""
    last_dispatched_text = ""
    last_dispatched_at = 0.0
    stream_open = False
    max_samples = settings.audio_sample_rate * settings.audio_max_utterance_seconds

    async def publish_mic_state(new_state: str, level: float = 0.0) -> None:
        changed = state.mic_state != new_state
        state.mic_state = new_state
        state.mic_level = level
        if changed:
            await state.events.publish("awareness", state.awareness_snapshot())

    async def close_stream() -> None:
        nonlocal stream_open, buffered_samples, utterance_active, last_partial, last_transcribed_at
        if stream_open:
            try:
                await capture.stop()
            except Exception:
                pass
            stream_open = False
        blocks.clear()
        buffered_samples = 0
        utterance_active = False
        last_partial = ""
        last_transcribed_at = 0.0

    await publish_mic_state("off")
    await state.log("Voice engine ready (one-click mic off by default for privacy)", component="audio")

    try:
        while state.running:
            should_capture = (state.mic_permission_granted and not state.mic_muted) or state.mic_enabled or state.push_to_talk_active

            if not should_capture:
                if stream_open:
                    await close_stream()
                state.conversation.close_conversation_window()
                target_state = "muted" if (state.mic_permission_granted and state.mic_muted) else "permission_needed"
                await publish_mic_state(target_state)
                await asyncio.sleep(0.15)
                continue

            # Return smoothly from follow-up LISTENING window to STANDBY on silence timeout.
            if state.wake_word_enabled and state.conversation.check_timeout():
                await state.events.publish("awareness", state.awareness_snapshot())
                await state.log("Follow-up window expired — returning to wake-word standby", component="audio")

            if not stream_open:
                try:
                    await capture.start()
                    stream_open = True
                    await publish_mic_state("listening")
                    await state.log("Microphone active — speak naturally; ORBIT executes automatically when you pause", component="audio")
                except Exception as exc:
                    state.mic_enabled = False
                    state.push_to_talk_active = False
                    state.last_error = f"Microphone unavailable: {exc}"
                    await publish_mic_state("error")
                    await state.log(state.last_error, level="error", component="audio")
                    await asyncio.sleep(0.5)
                    continue

            try:
                block = await asyncio.wait_for(capture.queue.get(), timeout=0.25)
            except asyncio.TimeoutError:
                continue

            now = asyncio.get_running_loop().time()
            # DC-offset removal improves SNR & Whisper accuracy on laptop mic arrays.
            if block.size:
                centered = block - float(np.mean(block))
                rms = float(np.sqrt(np.mean(np.square(centered))))
            else:
                centered = block
                rms = 0.0
            state.mic_level = rms
            # Echo guard: require stronger energy while local TTS speaks so speaker output doesn't self-trigger.
            speaking_tts = bool(is_tts_speaking and is_tts_speaking())
            active_threshold = noise_floor.update(rms, utterance_active) * (1.75 if speaking_tts else 1.0)
            state.latency.record("voice_capture_ms", float(settings.audio_block_ms))

            if state.push_to_talk_active:
                utterance_active = True
                blocks.append(centered)
                buffered_samples += centered.size
                last_voice_at = now
                await publish_mic_state("listening", rms)
                while buffered_samples > max_samples and blocks:
                    removed = blocks.pop(0)
                    buffered_samples -= removed.size
                continue

            # One-click automatic VAD mode with adaptive noise suppression & barge-in interruption.
            if rms >= active_threshold:
                speech_blocks_streak += 1
                if not utterance_active:
                    blocks.clear()
                    buffered_samples = 0
                    utterance_active = True
                    barge_in_sent = False
                    state.latency.mark("voice_onset_ns")
                    await publish_mic_state("listening", rms)
                # Trigger barge-in after ~300ms of sustained speech while TTS or an active task is running.
                if speech_blocks_streak >= 3 and not barge_in_sent and on_barge_in is not None:
                    barge_in_sent = True
                    if speaking_tts:
                        state.barge_ins_detected += 1
                        await on_barge_in()
            else:
                speech_blocks_streak = 0
            if utterance_active:
                blocks.append(centered)
                buffered_samples += centered.size
            if rms >= active_threshold:
                last_voice_at = now

            while buffered_samples > max_samples and blocks:
                removed = blocks.pop(0)
                buffered_samples -= removed.size

            enough_audio = buffered_samples >= int(settings.audio_sample_rate * 1.1)
            interval_elapsed = now - last_transcribed_at >= settings.audio_transcribe_interval_seconds
            silence_elapsed = utterance_active and (now - last_voice_at >= settings.audio_silence_seconds)

            # Streaming partial transcript for immediate visual feedback.
            if utterance_active and enough_audio and interval_elapsed and not silence_elapsed:
                audio = np.concatenate(blocks).astype(np.float32, copy=False)
                try:
                    partial = await transcriber.transcribe(audio)
                    if partial and partial.casefold() != last_partial.casefold():
                        last_partial = partial
                        await state.events.publish("transcript", {
                            "text": partial,
                            "version": state.intent.version,
                            "final": False,
                            "updated_at": time.time(),
                        })
                except Exception:
                    pass
                last_transcribed_at = now

            # Finalize & auto-execute when speech ends!
            if silence_elapsed and utterance_active:
                speech_end_ms = (now - last_voice_at) * 1000.0
                state.latency.mark("voice_end_ns")
                await state.record_metric("speech_end_detection_ms", speech_end_ms)
                if buffered_samples >= int(settings.audio_sample_rate * 0.35):
                    await publish_mic_state("transcribing", 0.0)
                    await state.set_conversation_state(ConversationState.TRANSCRIBING)
                    await state.set_phase("understanding")
                    t0 = time.perf_counter()
                    audio = np.concatenate(blocks).astype(np.float32, copy=False)
                    try:
                        text = await transcriber.transcribe(audio)
                        transcribe_ms = (time.perf_counter() - t0) * 1000.0
                        await state.record_metric("speech_transcription_ms", transcribe_ms)
                        in_followup = state.conversation.in_conversation_window()
                        dispatch_text = ""

                        if text and state.wake_word_enabled and not in_followup:
                            matched, trailing = match_wake_phrase(text, state.wake_word_phrase)
                            if not matched:
                                state.conversation.false_wake_rejections += 1
                                await state.set_conversation_state(ConversationState.STANDBY)
                            else:
                                t_wake = time.perf_counter()
                                state.conversation.enter_wake(detection_ms=transcribe_ms)
                                await state.record_metric("wake_detection_ms", transcribe_ms)
                                await state.events.publish("awareness", state.awareness_snapshot())
                                if tts:
                                    tts.play_chime_async("wake")
                                if trailing and not is_noise_or_hallucination(trailing):
                                    # User spoke "Hey ORBIT, <command>" in one breath!
                                    dispatch_text = trailing
                                    state.conversation.open_conversation_window()
                                    await state.events.publish("awareness", state.awareness_snapshot())
                                else:
                                    # Acknowledge wake-only phrase immediately with local TTS (zero Gemini!).
                                    await state.set_conversation_state(ConversationState.ACKNOWLEDGING)
                                    await state.set_phase("listening")
                                    ack = state.wake_ack_phrase or "Hmm?"
                                    if tts and tts.enabled:
                                        await tts.speak_now(ack)
                                    ack_ms = (time.perf_counter() - t_wake) * 1000.0
                                    state.conversation.last_ack_ms = round(ack_ms, 1)
                                    await state.record_metric("wake_ack_ms", ack_ms)
                                    state.conversation.open_conversation_window()
                                    await state.events.publish("awareness", state.awareness_snapshot())
                                    await state.log(f"Wake word detected — acknowledged “{ack}” ({ack_ms:.0f} ms)", component="audio")
                        elif text:
                            dispatch_text = text
                            if in_followup and state.wake_word_enabled:
                                state.conversation.followup_commands += 1

                        if dispatch_text and not is_noise_or_hallucination(dispatch_text):
                            norm = " ".join(dispatch_text.casefold().split())
                            now_wall = time.monotonic()
                            if norm == last_dispatched_text and (now_wall - last_dispatched_at) < 2.5:
                                await state.log(f"Skipped duplicate voice command: {dispatch_text}", component="audio")
                            else:
                                last_dispatched_text = norm
                                last_dispatched_at = now_wall
                                state.latency.mark("voice_final_ns")
                                await state.set_conversation_state(ConversationState.UNDERSTANDING)
                                await state.update_intent(dispatch_text, force=True, trigger_inference=False)
                                await state.events.publish("transcript", {
                                    "text": dispatch_text,
                                    "version": state.intent.version,
                                    "final": True,
                                    "updated_at": time.time(),
                                })
                                await state.log(f"Voice command ({transcribe_ms:.0f} ms): {dispatch_text}", component="audio")
                                if on_final_command is not None and not state.mic_muted:
                                    await on_final_command(dispatch_text)
                                    if state.wake_word_enabled:
                                        state.conversation.open_conversation_window()
                        elif text and not (state.wake_word_enabled and not in_followup):
                            await state.log(f"Ignored ambient noise/hallucination: {text[:80]}", component="audio")
                            if not state.conversation.in_conversation_window():
                                await state.set_conversation_state(ConversationState.STANDBY)
                    except Exception as exc:
                        await state.set_conversation_state(ConversationState.ERROR)
                        await state.log(f"Speech recognition error: {exc}", level="error", component="audio")

                blocks.clear()
                buffered_samples = 0
                utterance_active = False
                speech_blocks_streak = 0
                barge_in_sent = False
                last_partial = ""
                last_transcribed_at = 0.0
                await publish_mic_state("listening")
    finally:
        await close_stream()
        await publish_mic_state("off")
