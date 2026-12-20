import asyncio
import base64
import io
import time
from PIL import Image, ImageChops, ImageStat
try:
    import mss
except (ImportError, OSError):
    mss = None
from app.automation.windows_desktop import get_active_window_info
from app.config import settings
from app.core.state import FrameSnapshot, RuntimeState


def _capture() -> Image.Image:
    if mss is None:
        raise RuntimeError("MSS screen capture library is unavailable on this host.")
    with mss.mss() as capture:
        monitors = capture.monitors
        index = settings.screen_monitor
        if index < 1 or index >= len(monitors):
            index = 1
        raw = capture.grab(monitors[index])
        return Image.frombytes("RGB", raw.size, raw.rgb)


def _jpeg(image: Image.Image, quality: int = 72) -> bytes:
    buffer = io.BytesIO()
    image.save(buffer, format="JPEG", quality=quality, optimize=True)
    return buffer.getvalue()


def _change_score(previous: Image.Image | None, current: Image.Image) -> float:
    if previous is None:
        return 100.0
    a = previous.resize((64, 36)).convert("L")
    b = current.resize((64, 36)).convert("L")
    diff = ImageChops.difference(a, b)
    return float(ImageStat.Stat(diff).mean[0])


async def capture_once(state: RuntimeState) -> FrameSnapshot:
    """Capture a single fresh desktop frame on demand (never persisted to disk)."""
    t0 = time.perf_counter()
    image = await asyncio.to_thread(_capture)
    capture_ms = (time.perf_counter() - t0) * 1000.0
    captured_at = time.time()
    captured_mono = time.perf_counter()
    prev = state.latest_frame.image if state.latest_frame is not None else None
    t_diff = time.perf_counter()
    score = _change_score(prev, image)
    diff_ms = (time.perf_counter() - t_diff) * 1000.0
    state.last_capture_ms = capture_ms
    state.last_change_detect_ms = diff_ms
    state.latency.record("screen_capture_ms", capture_ms)
    state.latency.record("change_detection_ms", diff_ms)
    active = state.active_app or {}
    next_id = (state.latest_frame.frame_id + 1) if state.latest_frame is not None else 1
    frame = FrameSnapshot(
        frame_id=next_id,
        captured_at=captured_at,
        width=image.width,
        height=image.height,
        jpeg=_jpeg(image),
        image=image,
        captured_mono=captured_mono,
        window_hwnd=active.get("hwnd"),
        window_title=str(active.get("title") or ""),
    )
    await state.update_frame(frame, score >= settings.screen_change_threshold, score)
    return frame


async def screen_capture_loop(state: RuntimeState) -> None:
    active_interval = 1.0 / max(1.0, min(settings.screen_fps, 30.0))
    idle_interval = 1.0 / max(0.25, min(settings.screen_idle_fps, 5.0))
    preview_interval = 1.0 / max(0.5, settings.screen_preview_fps)
    previous_for_diff: Image.Image | None = None
    frame_id = 0
    last_preview = 0.0
    last_awareness_push = 0.0
    last_app_check = 0.0
    last_hwnd: int | None = None
    unchanged_streak = 0
    fps_window_start = time.monotonic()
    fps_window_count = 0
    await state.log("Adaptive screen perception loop started (preview off by default)", component="perception")

    while state.running:
        started = time.perf_counter()
        now_mono = time.monotonic()
        window_changed = False

        # Always keep lightweight active-window metadata current every ~0.8s when active.
        app_poll_interval = 1.5 if state.paused else 0.8
        if now_mono - last_app_check >= app_poll_interval:
            last_app_check = now_mono
            app_info = await asyncio.to_thread(get_active_window_info)
            if app_info is not None:
                prev_title = state.active_app.get("title") if state.active_app else None
                cur_hwnd = app_info.get("hwnd")
                window_changed = (cur_hwnd is not None and cur_hwnd != last_hwnd) or (app_info["title"] != prev_title)
                last_hwnd = cur_hwnd
                state.active_app = app_info
                if window_changed:
                    unchanged_streak = 0
                if window_changed or now_mono - last_awareness_push >= 5.0:
                    last_awareness_push = now_mono
                    await state.events.publish("awareness", state.awareness_snapshot())

        if not state.observation_enabled:
            await asyncio.sleep(0.5)
            continue

        try:
            t_cap = time.perf_counter()
            image = await asyncio.to_thread(_capture)
            capture_ms = (time.perf_counter() - t_cap) * 1000.0
            captured_at = time.time()
            captured_mono = time.perf_counter()

            t_diff = time.perf_counter()
            score = _change_score(previous_for_diff, image)
            diff_ms = (time.perf_counter() - t_diff) * 1000.0

            state.last_capture_ms = capture_ms
            state.last_change_detect_ms = diff_ms
            state.latency.record("screen_capture_ms", capture_ms)
            state.latency.record("change_detection_ms", diff_ms)

            changed = window_changed or score >= settings.screen_change_threshold
            if changed:
                previous_for_diff = image.copy()
                unchanged_streak = 0
            else:
                unchanged_streak += 1

            fps_window_count += 1
            if now_mono - fps_window_start >= 2.0:
                state.observed_fps = fps_window_count / max(0.001, now_mono - fps_window_start)
                fps_window_start = now_mono
                fps_window_count = 0

            frame_id = max(frame_id + 1, (state.latest_frame.frame_id + 1) if state.latest_frame else 1)
            # Only encode JPEG eagerly when changed, first frame, or preview is explicitly enabled.
            jpeg_bytes = _jpeg(image) if (changed or state.preview_enabled or state.latest_frame is None) else state.latest_frame.jpeg
            active = state.active_app or {}
            frame = FrameSnapshot(
                frame_id=frame_id,
                captured_at=captured_at,
                width=image.width,
                height=image.height,
                jpeg=jpeg_bytes,
                image=image,
                captured_mono=captured_mono,
                window_hwnd=active.get("hwnd"),
                window_title=str(active.get("title") or ""),
            )
            await state.update_frame(frame, changed, score)

            # Never transmit continuous screenshots over WebSocket unless preview is explicitly enabled.
            if state.preview_enabled and now_mono - last_preview >= preview_interval:
                await state.events.publish("screen", {
                    "frame_id": frame_id,
                    "captured_at": captured_at,
                    "width": image.width,
                    "height": image.height,
                    "jpeg_base64": base64.b64encode(frame.jpeg).decode("ascii"),
                    "change_score": round(score, 2),
                    "window_title": str(active.get("title") or ""),
                    "app_name": str(active.get("app_name") or ""),
                })
                last_preview = now_mono
            elif now_mono - last_awareness_push >= 4.0:
                last_awareness_push = now_mono
                await state.events.publish("awareness", state.awareness_snapshot())
        except Exception as exc:
            state.last_error = f"Screen capture: {exc}"
            await state.log(state.last_error, level="error", component="perception")
            await asyncio.sleep(1.5)

        # Adaptive frequency: slow down when screen is idle or agent is paused.
        use_idle = state.paused or unchanged_streak >= 3
        target_interval = idle_interval if use_idle else active_interval
        elapsed = time.perf_counter() - started
        await asyncio.sleep(max(0.05, target_interval - elapsed))
