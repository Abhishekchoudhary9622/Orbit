import asyncio
from typing import Any
import numpy as np
try:
    import sounddevice as sd
except (ImportError, OSError) as _sd_err:  # Headless Linux / missing PortAudio
    sd = None
    _SD_IMPORT_ERROR = str(_sd_err)
else:
    _SD_IMPORT_ERROR = ""
from app.config import settings


def list_input_devices() -> dict[str, Any]:
    """Enumerate actual audio input (microphone) devices reported by the OS."""
    if sd is None:
        return {"ok": False, "default_index": None, "devices": [], "error": f"Audio backend unavailable: {_SD_IMPORT_ERROR}"}
    try:
        devices = sd.query_devices()
        default_in = None
        try:
            d = sd.default.device
            default_in = int(d[0])
        except Exception:
            default_in = None
        inputs = []
        for idx, dev in enumerate(devices):
            max_in = int(dev.get("max_input_channels") or 0)
            if max_in > 0:
                inputs.append({
                    "index": idx,
                    "name": str(dev.get("name") or f"Input {idx}"),
                    "channels": max_in,
                    "default_samplerate": float(dev.get("default_samplerate") or 0.0),
                    "is_default": idx == default_in,
                })
        return {"ok": True, "default_index": default_in, "devices": inputs}
    except Exception as exc:
        return {"ok": False, "default_index": None, "devices": [], "error": str(exc)}


class AudioCapture:
    """Microphone callback that moves small PCM blocks into an asyncio queue."""

    def __init__(self) -> None:
        self.queue: asyncio.Queue[np.ndarray] = asyncio.Queue(maxsize=64)
        self.loop: asyncio.AbstractEventLoop | None = None
        self.stream: sd.InputStream | None = None

    def _offer(self, block: np.ndarray) -> None:
        if self.queue.full():
            try:
                self.queue.get_nowait()
            except asyncio.QueueEmpty:
                pass
        try:
            self.queue.put_nowait(block)
        except asyncio.QueueFull:
            pass

    def _callback(self, indata, frames, callback_time, status) -> None:
        if self.loop is not None:
            block = np.asarray(indata[:, 0], dtype=np.float32).copy()
            self.loop.call_soon_threadsafe(self._offer, block)

    async def start(self) -> None:
        if sd is None:
            raise RuntimeError(f"Microphone capture unavailable: {_SD_IMPORT_ERROR}")
        self.loop = asyncio.get_running_loop()
        blocksize = int(settings.audio_sample_rate * settings.audio_block_ms / 1000)
        self.stream = sd.InputStream(
            samplerate=settings.audio_sample_rate,
            channels=settings.audio_channels,
            dtype="float32",
            blocksize=blocksize,
            callback=self._callback,
        )
        self.stream.start()

    async def stop(self) -> None:
        if self.stream is not None:
            self.stream.stop()
            self.stream.close()
            self.stream = None
