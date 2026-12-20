"""Unit & integration tests for the Scogo AI real-time concurrent upgrade."""
from __future__ import annotations

import asyncio
import os
from pathlib import Path
import time

from PIL import Image
import pytest

from app.benchmarks.engine import run_pipeline_benchmark
from app.core.events import EventHub
from app.core.latency import LatencyTracker
from app.core.state import FrameSnapshot, RuntimeState
from app.execution.runner import ActionExecutor
from app.inference.agent import ActionCommand
from app.inference.model_client import sanitize_error_message
from app.providers.gemini_pool import GeminiKeyManager, GeminiKeyPool, QUOTA_POLICY_NOTE, load_env_gemini_keys
from app.security.dpapi_vault import DPAPIKeyVault, mask_secret


def test_dpapi_vault_encrypts_at_rest_and_masks(tmp_path: Path):
    vault_path = tmp_path / "keys.dpapi"
    vault = DPAPIKeyVault(path=vault_path)
    secret = "AIzaSyTestSecretKeyValue1234567890ABCD"
    rec = vault.add("Primary Test", secret)
    assert rec["label"] == "Primary Test"
    assert mask_secret(secret) == "AIza…ABCD"
    assert secret not in mask_secret(secret)

    # On Windows, plaintext key must NOT appear inside the encrypted vault file.
    if os.name == "nt":
        raw_bytes = vault_path.read_bytes()
        assert secret.encode("utf-8") not in raw_bytes

    # Duplicate key rejected.
    with pytest.raises(ValueError, match="already configured"):
        vault.add("Duplicate", secret)

    reloaded = DPAPIKeyVault(path=vault_path).load_all()
    assert len(reloaded) == 1
    assert reloaded[0]["secret"] == secret

    assert vault.update(rec["key_id"], enabled=False)["enabled"] is False
    assert vault.remove(rec["key_id"]) is True
    assert vault.load_all() == []


def test_gemini_pool_round_robin_cooldown_and_redaction(tmp_path: Path):
    vault = DPAPIKeyVault(path=tmp_path / "pool.dpapi")
    pool = GeminiKeyPool(vault=vault, env_key="", load_from_env=False)
    k1 = pool.add_key("Key A", "AIzaSyKeyA0000000000000000001")
    k2 = pool.add_key("Key B", "AIzaSyKeyB0000000000000000002")
    k3 = pool.add_key("Key C", "AIzaSyKeyC0000000000000000003")

    # Round-robin order across eligible keys.
    picks = [pool.select_next().key_id for _ in range(4)]
    assert picks == [k1["key_id"], k2["key_id"], k3["key_id"], k1["key_id"]]

    # Rate-limited key goes into cooldown and is skipped immediately.
    pool.record_failure(k1["key_id"], "HTTP 429", status_code=429, retry_after_seconds=30.0)
    pool.update_key(k2["key_id"], enabled=False)
    for _ in range(3):
        assert pool.select_next().key_id == k3["key_id"]

    # Public status never leaks full keys and carries honest quota disclaimer.
    st = pool.status()
    serialized = str(st)
    assert "AIzaSyKeyA0000000000000000001" not in serialized
    assert "AIzaSyKeyB0000000000000000002" not in serialized
    assert "AIzaSyKeyC0000000000000000003" not in serialized
    assert st["policy_note"] == QUOTA_POLICY_NOTE
    assert st["eligible_keys"] == 1


def test_gemini_pool_sequential_single_hop_failover(tmp_path: Path):
    vault = DPAPIKeyVault(path=tmp_path / "failover.dpapi")
    pool = GeminiKeyPool(vault=vault, env_key="", load_from_env=False)
    k1 = pool.add_key("Primary", "AIzaSyFailKey1000000000000001")
    k2 = pool.add_key("Secondary", "AIzaSyFailKey2000000000000002")

    calls: list[str] = []

    class Fake429(Exception):
        status_code = 429

    async def op(rec):
        calls.append(rec.key_id)
        if rec.key_id == k1["key_id"]:
            raise Fake429("rate limited")
        return "ok-from-secondary"

    res, used_id = asyncio.run(
        pool.execute_with_failover(
            op,
            classify_error=lambda exc: (getattr(exc, "status_code", 500), str(exc)),
            extract_retry_after=lambda _exc: 10.0,
        )
    )
    assert res == "ok-from-secondary"
    assert used_id == k2["key_id"]
    # Strictly sequential: primary tried once, then secondary tried once (no duplicate fan-out).
    assert calls == [k1["key_id"], k2["key_id"]]


def test_latency_tracker_percentiles_and_aliases():
    tracker = LatencyTracker(window_size=50)
    for v in (10.0, 20.0, 30.0, 40.0, 100.0):
        tracker.record("intent_processing_ms", v)
    s = tracker.summary("intent_classification_ms")
    assert s["count"] == 5
    assert s["median_ms"] == 30.0
    assert s["p95_ms"] == 100.0
    assert s["p99_ms"] == 100.0
    assert s["last_ms"] == 100.0


def test_stale_window_switch_rejected_by_executor():
    async def _run():
        events = EventHub()
        state = RuntimeState(events)
        state.paused = False
        q: asyncio.Queue[ActionCommand] = asyncio.Queue()
        executor = ActionExecutor(state, q)

        img = Image.new("RGB", (640, 360), color=(30, 30, 40))
        frame = FrameSnapshot(
            frame_id=1,
            captured_at=time.time(),
            width=640,
            height=360,
            jpeg=b"",
            image=img,
            captured_mono=time.perf_counter(),
            window_hwnd=1001,
            window_title="Notepad",
        )
        await state.update_frame(frame, changed=True, change_score=100.0)
        await state.update_intent("Click save", force=True)
        # Active window changed to a DIFFERENT HWND while model was deciding!
        state.active_app = {"hwnd": 2002, "title": "Chrome", "app_name": "Chrome"}

        cmd = ActionCommand(
            action_id="a1",
            action_type="click",
            source_frame_id=1,
            intent_version=state.intent.version,
            created_at=time.time(),
            confidence=0.9,
            x=0.5,
            y=0.5,
            target="Save button",
        )
        valid, reason, _f = await executor._validate(cmd)
        assert valid is False
        assert "Active window changed" in reason
        assert state.stale_frames_rejected == 1

    asyncio.run(_run())


def test_pipeline_benchmark_runs_cleanly_offline():
    report = asyncio.run(run_pipeline_benchmark(repeats=1, simulated_inference_ms=120.0, use_real_capture=False))
    assert report["kind"] == "local_concurrent_vs_sequential"
    assert report["total_scenarios"] == 8
    assert report["sequential"]["samples"] == 8
    assert report["concurrent"]["samples"] == 8
    assert report["concurrent"]["cancelled_inferences"] >= 1
    assert report["concurrent"]["stale_frames_rejected"] >= 1
    assert report["sequential"]["median_ms"] > report["concurrent"]["median_ms"]
    assert "peak_memory_kb" in report["concurrent"]
    assert "disclosure" in report


def test_load_env_gemini_keys_dedup_and_aq_redaction(tmp_path: Path):
    env_file = tmp_path / ".env"
    env_file.write_text(
        "GEMINI_API_KEY_2=AQ.DummyKeyTwo000000000000000002\n"
        "GEMINI_API_KEY_1=AQ.DummyKeyOne000000000000000001\n"
        "GEMINI_API_KEY_3=AQ.DummyKeyOne000000000000000001\n"
        "MODEL_API_KEY=AQ.DummyKeyFour00000000000000004\n",
        encoding="utf-8",
    )
    loaded = load_env_gemini_keys(env_file=env_file, environ={})
    assert [label for label, _ in loaded] == ["GEMINI_API_KEY_1", "GEMINI_API_KEY_2", "MODEL_API_KEY"]

    # Ensure AQ.* token format is scrubbed from errors/logs.
    msg = sanitize_error_message("upstream error with key AQ.DummyKeyOne000000000000000001 in header")
    assert "AQ.DummyKeyOne" not in msg
    assert "[REDACTED]" in msg

    # Compact status never exposes keys or internal details.
    vault = DPAPIKeyVault(path=tmp_path / "compact.dpapi")
    mgr = GeminiKeyManager(vault=vault, env_key="", load_from_env=False)
    assert mgr.compact_status() == "Not Configured"
    k1 = mgr.add_key("K1", "AQ.DummyCompactKey0000000000001")
    assert mgr.compact_status() == "Connected"
    mgr.record_failure(k1["key_id"], "HTTP 429", status_code=429, retry_after_seconds=30.0)
    assert mgr.compact_status() == "Rate Limited"


def test_deterministic_window_state_and_no_phantom_inference():
    from app.routing.router import route_command

    for phrase in ("minimize notepad", "maximize chrome", "restore it", "unminimize notepad", "minimize it", "scroll down", "type hello world"):
        dec = route_command(phrase, context={})
        assert dec.requires_llm is False, f"'{phrase}' unexpectedly required LLM ({dec.intent})!"

    async def _check():
        events = EventHub()
        state = RuntimeState(events)
        await state.update_intent("Open Notepad", force=True, trigger_inference=False)
        assert state.intent_requires_vision is False
        assert not state.inference_event.is_set()
        # A screen change must NOT wake inference_event when intent is local.
        img = Image.new("RGB", (64, 36), color=(10, 20, 30))
        frame = FrameSnapshot(frame_id=1, captured_at=time.time(), width=64, height=36, jpeg=b"", image=img)
        await state.update_frame(frame, changed=True, change_score=100.0)
        assert not state.inference_event.is_set()
        # Vision intent MUST wake inference_event.
        await state.update_intent("What is on my screen?", force=True, trigger_inference=True)
        assert state.intent_requires_vision is True
        assert state.inference_event.is_set()

    asyncio.run(_check())


def test_gemini_pool_recovers_after_cooldown_and_thread_safe(tmp_path: Path):
    import threading

    vault = DPAPIKeyVault(path=tmp_path / "recover.dpapi")
    pool = GeminiKeyManager(vault=vault, env_key="", load_from_env=False)
    k1 = pool.add_key("K1", "AQ.RecoverKeyOne000000000000001")
    k2 = pool.add_key("K2", "AQ.RecoverKeyTwo000000000000002")

    # Concurrent round-robin selection must never crash or starve.
    picked: list[str] = []
    lock = threading.Lock()

    def _worker():
        for _ in range(25):
            r = pool.select_next()
            if r:
                with lock:
                    picked.append(r.key_id)

    threads = [threading.Thread(target=_worker) for _ in range(4)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    assert len(picked) == 100
    assert picked.count(k1["key_id"]) == 50 and picked.count(k2["key_id"]) == 50

    # Short cooldown expires cleanly and key becomes eligible again.
    pool.record_failure(k1["key_id"], "HTTP 429", status_code=429, retry_after_seconds=0.15)
    assert pool.eligible_count() == 1
    time.sleep(0.2)
    assert pool.eligible_count() == 2
