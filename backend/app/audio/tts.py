"""Local Windows text-to-speech & subtle interface chimes (zero cloud calls, zero external packages)."""
from __future__ import annotations

import asyncio
import io
import math
import os
import re
import struct
import subprocess
import time
import wave

# Soft synthesized chimes played asynchronously via stdlib winsound (Windows only).
_CHIME_SPECS: dict[str, list[tuple[float, float, float]]] = {
    # list of (freq_hz, duration_s, amplitude)
    "wake": [(523.25, 0.085, 0.16), (659.25, 0.11, 0.18)],
    "listen": [(587.33, 0.075, 0.13)],
    "success": [(523.25, 0.08, 0.14), (783.99, 0.14, 0.16)],
    "error": [(311.13, 0.11, 0.15), (261.63, 0.14, 0.14)],
}


def _synthesize_chime_wav(kind: str, sample_rate: int = 22050) -> bytes:
    notes = _CHIME_SPECS.get(kind, _CHIME_SPECS["wake"])
    frames = bytearray()
    for freq, dur, amp in notes:
        total = max(1, int(sample_rate * dur))
        fade = max(1, int(sample_rate * 0.015))
        for i in range(total):
            env = 1.0
            if i < fade:
                env = i / fade
            elif i > total - fade:
                env = (total - i) / fade
            sample = amp * env * math.sin(2.0 * math.pi * freq * (i / sample_rate))
            frames.extend(struct.pack("<h", int(max(-1.0, min(1.0, sample)) * 32767)))
    buf = io.BytesIO()
    with wave.open(buf, "wb") as wf:
        wf.setnchannels(1)
        wf.setsampwidth(2)
        wf.setframerate(sample_rate)
        wf.writeframes(bytes(frames))
    return buf.getvalue()


def _play_chime_sync(kind: str) -> bool:
    if os.name != "nt":
        return False
    try:
        import winsound
        wav_bytes = _synthesize_chime_wav(kind)
        winsound.PlaySound(wav_bytes, winsound.SND_MEMORY)
        return True
    except Exception:
        return False


def _clean_for_speech(text: str) -> str:
    cleaned = re.sub(r"https?://\S+", "the requested link", text or "")
    cleaned = re.sub(r"[^A-Za-z0-9 .,?!'\"\-:;()]", " ", cleaned)
    cleaned = re.sub(r"\s+", " ", cleaned).strip()
    return cleaned[:220]


def list_tts_voices() -> list[str]:
    """Enumerate installed local Windows SpeechSynthesizer voices."""
    if os.name != "nt":
        return []
    ps = (
        "Add-Type -AssemblyName System.Speech; "
        "$s = New-Object System.Speech.Synthesis.SpeechSynthesizer; "
        "$s.GetInstalledVoices() | ForEach-Object { $_.VoiceInfo.Name }"
    )
    try:
        out = subprocess.check_output(
            ["powershell", "-NoProfile", "-NonInteractive", "-Command", ps],
            text=True,
            timeout=6.0,
        )
        return [line.strip() for line in out.splitlines() if line.strip()]
    except Exception:
        return []


def _speak_sync(text: str, voice_name: str = "") -> bool:
    if os.name != "nt":
        return False
    safe = _clean_for_speech(text).replace("'", "''")
    if not safe:
        return False
    voice_line = ""
    if voice_name:
        safe_voice = voice_name.replace("'", "''")[:120]
        voice_line = f"try {{ $s.SelectVoice('{safe_voice}') }} catch {{ }}; "
    ps = (
        "Add-Type -AssemblyName System.Speech; "
        "$s = New-Object System.Speech.Synthesis.SpeechSynthesizer; "
        f"{voice_line}"
        "$s.Rate = 1; "
        f"$s.Speak('{safe}')"
    )
    try:
        completed = subprocess.run(
            ["powershell", "-NoProfile", "-NonInteractive", "-Command", ps],
            capture_output=True,
            timeout=15,
        )
        return completed.returncode == 0
    except Exception:
        return False


class LocalTTS:
    def __init__(self, enabled: bool = True, sound_effects: bool = True, voice_name: str = "") -> None:
        self.enabled = enabled
        self.sound_effects = sound_effects
        self.voice_name = voice_name
        self._current_task: asyncio.Task[bool] | None = None
        self._last_finished_mono: float = 0.0

    def is_speaking(self) -> bool:
        return self._current_task is not None and not self._current_task.done()

    def recently_spoke(self, grace_seconds: float = 0.45) -> bool:
        return self.is_speaking() or (time.monotonic() - self._last_finished_mono) < grace_seconds

    def play_chime_async(self, kind: str) -> None:
        if not self.sound_effects:
            return
        try:
            loop = asyncio.get_running_loop()
            loop.create_task(asyncio.to_thread(_play_chime_sync, kind))
        except RuntimeError:
            pass

    def speak_async(self, text: str) -> None:
        if not self.enabled or not text:
            return
        if self._current_task is not None and not self._current_task.done():
            self._current_task.cancel()

        async def _run() -> bool:
            try:
                return await asyncio.to_thread(_speak_sync, text, self.voice_name)
            finally:
                self._last_finished_mono = time.monotonic()

        try:
            loop = asyncio.get_running_loop()
            self._current_task = loop.create_task(_run())
        except RuntimeError:
            pass

    async def speak_now(self, text: str) -> bool:
        """Speak immediately and await completion (used for brief wake acknowledgments)."""
        if not self.enabled or not text:
            return False
        try:
            return await asyncio.to_thread(_speak_sync, text, self.voice_name)
        finally:
            self._last_finished_mono = time.monotonic()

    def stop(self) -> None:
        if self._current_task is not None and not self._current_task.done():
            self._current_task.cancel()
            self._last_finished_mono = time.monotonic()
