"""High-resolution monotonic pipeline latency instrumentation (zero external deps)."""
from __future__ import annotations

from collections import deque
import statistics
import threading
import time
from typing import Any

PIPELINE_STAGES = (
    "voice_capture_ms",
    "speech_end_detection_ms",
    "speech_transcription_ms",
    "intent_classification_ms",
    "screen_capture_ms",
    "change_detection_ms",
    "inference_start_ms",
    "first_model_token_ms",
    "command_completion_ms",
    "execution_start_ms",
    "execution_completion_ms",
    "final_verification_ms",
    "voice_to_intent_ms",
    "voice_to_action_ms",
    "screen_to_inference_ms",
    "time_to_first_action_ms",
    "end_to_end_ms",
)

# Map legacy metric names to canonical stage names so existing code feeds telemetry seamlessly.
_STAGE_ALIASES = {
    "intent_processing_ms": "intent_classification_ms",
    "execution_latency_ms": "execution_completion_ms",
    "model_stream_duration_ms": "command_completion_ms",
    "perception_to_action_ms": "screen_to_inference_ms",
}


def percentile(values: list[float], q: float) -> float | None:
    if not values:
        return None
    ordered = sorted(values)
    idx = min(len(ordered) - 1, max(0, int(round((len(ordered) - 1) * q))))
    return round(ordered[idx], 2)


class LatencyTracker:
    """Thread-safe rolling monotonic latency collector with p50/p95/p99 summaries."""

    def __init__(self, window_size: int = 120) -> None:
        self._lock = threading.Lock()
        self._window_size = max(16, window_size)
        self._samples: dict[str, deque[float]] = {}
        self._last: dict[str, tuple[float, float]] = {}  # stage -> (value_ms, wall_ts)
        # Monotonic correlation marks (perf_counter_ns) for cross-stage derived latencies.
        self.marks: dict[str, int] = {}

    def mark(self, name: str, ns: int | None = None) -> int:
        ts = time.perf_counter_ns() if ns is None else ns
        with self._lock:
            self.marks[name] = ts
        return ts

    def elapsed_since_ms(self, mark_name: str, end_ns: int | None = None) -> float | None:
        with self._lock:
            start = self.marks.get(mark_name)
        if start is None:
            return None
        now = time.perf_counter_ns() if end_ns is None else end_ns
        return max(0.0, (now - start) / 1_000_000.0)

    def record(self, stage: str, value_ms: float) -> None:
        if value_ms < 0 or value_ms != value_ms:  # skip NaN / negative
            return
        canonical = _STAGE_ALIASES.get(stage, stage)
        val = round(float(value_ms), 2)
        now = time.time()
        with self._lock:
            buf = self._samples.get(canonical)
            if buf is None:
                buf = deque(maxlen=self._window_size)
                self._samples[canonical] = buf
            buf.append(val)
            self._last[canonical] = (val, now)

    def summary(self, stage: str) -> dict[str, Any]:
        with self._lock:
            vals = list(self._samples.get(stage, ()))
            last = self._last.get(stage)
        if not vals:
            return {
                "stage": stage,
                "count": 0,
                "last_ms": None,
                "median_ms": None,
                "mean_ms": None,
                "p95_ms": None,
                "p99_ms": None,
                "updated_at": None,
            }
        return {
            "stage": stage,
            "count": len(vals),
            "last_ms": last[0] if last else vals[-1],
            "median_ms": round(statistics.median(vals), 2),
            "mean_ms": round(statistics.mean(vals), 2),
            "p95_ms": percentile(vals, 0.95),
            "p99_ms": percentile(vals, 0.99),
            "updated_at": last[1] if last else None,
        }

    def snapshot(self) -> dict[str, dict[str, Any]]:
        with self._lock:
            keys = sorted(set(PIPELINE_STAGES) | set(self._samples.keys()))
        return {k: self.summary(k) for k in keys if k in PIPELINE_STAGES or k in self._samples}

    def reset(self) -> None:
        with self._lock:
            self._samples.clear()
            self._last.clear()
            self.marks.clear()
