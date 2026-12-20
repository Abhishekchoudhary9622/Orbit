"""Compare full-response (sequential) vs first-action streaming latency.

This benchmark intentionally does not execute desktop actions. It uses the same
screen image, instruction, model, and prompt for both modes and measures the
point at which a complete action object becomes available.
"""
import argparse
import asyncio
import json
import statistics
import time
from pathlib import Path
from PIL import Image
import mss
from app.config import settings
from app.core.state import FrameSnapshot
from app.inference.model_client import ModelClient


def capture_frame() -> FrameSnapshot:
    with mss.mss() as capture:
        monitor = capture.monitors[settings.screen_monitor if settings.screen_monitor < len(capture.monitors) else 1]
        shot = capture.grab(monitor)
        image = Image.frombytes("RGB", shot.size, shot.rgb)
        import io
        buffer = io.BytesIO()
        image.save(buffer, format="JPEG", quality=72)
        return FrameSnapshot(
            frame_id=1,
            captured_at=time.time(),
            width=image.width,
            height=image.height,
            jpeg=buffer.getvalue(),
            image=image,
        )


def percentile(values: list[float], q: float) -> float:
    ordered = sorted(values)
    if not ordered:
        return 0.0
    index = min(len(ordered) - 1, max(0, round((len(ordered) - 1) * q)))
    return ordered[index]


async def run(args) -> None:
    model = ModelClient()
    frame = capture_frame()
    sequential_times: list[float] = []
    streaming_times: list[float] = []
    rows = []
    try:
        for index in range(args.repeats):
            # Alternate order to reduce systematic warm-up/order bias.
            modes = ["sequential", "streaming"] if index % 2 == 0 else ["streaming", "sequential"]
            pair = {}
            for mode in modes:
                if mode == "sequential":
                    action, elapsed = await model.complete_action(frame, args.instruction)
                    sequential_times.append(elapsed)
                    pair[mode] = {"ms": round(elapsed, 2), "action_received": action is not None}
                else:
                    start = time.perf_counter()
                    first_action_ms = None
                    async for action, elapsed in model.stream_action(frame, args.instruction):
                        first_action_ms = elapsed
                        break
                    measured = first_action_ms if first_action_ms is not None else (time.perf_counter() - start) * 1000.0
                    streaming_times.append(measured)
                    pair[mode] = {"ms": round(measured, 2), "action_received": first_action_ms is not None}
            rows.append({"sample": index + 1, **pair})
            print(f"sample {index + 1}/{args.repeats}: sequential={pair['sequential']['ms']}ms, streaming-first-action={pair['streaming']['ms']}ms")
    finally:
        await model.close()

    def summary(values: list[float]) -> dict:
        return {
            "samples": len(values),
            "median_ms": round(statistics.median(values), 2) if values else None,
            "mean_ms": round(statistics.mean(values), 2) if values else None,
            "p95_ms": round(percentile(values, 0.95), 2) if values else None,
        }

    seq = summary(sequential_times)
    stream = summary(streaming_times)
    reduction = None
    if seq["median_ms"] and stream["median_ms"] is not None:
        reduction = round((seq["median_ms"] - stream["median_ms"]) / seq["median_ms"] * 100.0, 2)
    report = {
        "model": settings.model_name,
        "instruction": args.instruction,
        "screen": {"width": frame.width, "height": frame.height},
        "method": "Same model, prompt, screenshot, and instruction. Sequential waits for the full JSON response; streaming stops the timer when the first complete action object is emitted.",
        "sequential_full_response": seq,
        "streaming_first_action": stream,
        "median_time_reduction_percent": reduction,
        "samples": rows,
        "caveat": "Model/network variance applies. This isolates model response timing; it is not full voice-to-action latency and does not execute desktop actions.",
    }
    out = Path(args.output)
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(json.dumps(report, indent=2), encoding="utf-8")
    print("\nBenchmark summary")
    print(json.dumps({"sequential": seq, "streaming": stream, "median_time_reduction_percent": reduction}, indent=2))
    print(f"Report saved to: {out.resolve()}")


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--instruction", required=True, help="A safe, repeatable task, e.g. 'Click the browser address bar'.")
    parser.add_argument("--repeats", type=int, default=5)
    parser.add_argument("--output", default="benchmark-results/latest.json")
    args = parser.parse_args()
    if not 2 <= args.repeats <= 30:
        raise SystemExit("--repeats must be between 2 and 30")
    asyncio.run(run(args))


if __name__ == "__main__":
    main()
