# ORBIT — Technical Architecture Reference

This document summarizes the implemented runtime architecture of **ORBIT (Operation Theater AI)** as committed in this repository.

## 1. Process & Lifecycle Model
- **`backend/orbit_launcher.py`** is the Windows entry point referenced by `ORBIT.lnk`.
  - Acquires a named Win32 singleton mutex (`Local\ORBIT_AI_LAUNCHER_MUTEX`) to prevent duplicate double-click races.
  - Always spawns `uvicorn` with console `python.exe` and `CREATE_NO_WINDOW` (avoiding `pythonw.exe`'s `sys.stdout is None` crash in `uvicorn`'s logging formatter).
  - Attaches the child backend to a Win32 Job Object (`JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE`) so hard termination never leaves orphan processes on port `8765`.
  - Writes structured JSON PID state to `backend/data/orbit.pid` (`launcher_pid`, `backend_stub_pid`, real listening `backend_pid`).
  - Cleans stale PID files on cold start, performs atomic `SO_EXCLUSIVEADDRUSE` port checks, exits `2` on non-ORBIT port conflicts without killing unrelated processes, and retries crashed backends up to `MAX_RESTARTS = 3` (resetting after `60s` healthy uptime).

## 2. Four Concurrent Asynchronous Loops
All four loops run inside FastAPI's `lifespan` on a single `asyncio` event loop, coordinating through `RuntimeState` (`backend/app/core/state.py`):

| Loop | Module | Responsibility | Concurrency Mechanism |
|---|---|---|---|
| **OBSERVE** | `app/perception/screen.py` | MSS screen capture, `64×36` luma diff, active-window `HWND` tracking, opt-in JPEG preview broadcast | `asyncio.to_thread()` + bounded 12-frame ring + adaptive idle/active FPS |
| **LISTEN** | `app/audio/transcriber.py` | Single `sounddevice` stream, adaptive noise floor, local wake-word (`"Hey ORBIT"`), Faster-Whisper ASR, echo guard, barge-in | Bounded `asyncio.Queue(maxsize=64)` + `to_thread()` ASR + 12-state `ConversationTracker` |
| **INFER** | `app/inference/agent.py` | Event-driven streaming vision inference when `state.intent_requires_vision` is true; cancelled immediately on newer intent | `asyncio.wait(FIRST_COMPLETED)` racing generation vs `intent_event` |
| **EXECUTE** | `app/execution/runner.py` | Validated Win32/PyAutoGUI execution with freshness, `HWND` stability, pixel-region stability, risk gating, and post-action verification | `asyncio.Lock` serializes conflicting OS inputs while Observe/Listen/Infer stay live |

## 3. Local-First Routing & Phantom-Call Prevention
- `app/routing/router.py` evaluates every command deterministically before any cloud request is made:
  - App launches (`open_app`), window focus/minimize/maximize/restore/close (`set_window_state`, `focus_window`, `close_window`), folders/files, URLs/web search, scrolling, volume, typing, and contextual follow-ups (`close it`, `minimize it`, `open the second one`, `switch back`, `cancel/stop`).
- `RuntimeState.update_intent(..., trigger_inference=...)` sets `intent_requires_vision=False` for local commands so desktop frame changes **never** trigger redundant background Gemini requests.

## 4. Backend-Only Multi-Key Gemini Failover
- `app/providers/gemini_pool.py` (`GeminiKeyManager`):
  - Reads `GEMINI_API_KEY_1..N`, `GEMINI_API_KEY`, and `MODEL_API_KEY` from process environment / `backend/.env` (with optional Windows DPAPI vault support in `app/security/dpapi_vault.py`).
  - Thread-safe round-robin selection protected by `threading.Lock`.
  - Per-key `CircuitBreaker` tuned by HTTP status (`401/403`: `120s`, `429`: `Retry-After` or `30s`, `5xx/504`: `15s` after 2 consecutive failures).
  - Sequential single-hop failover across `test_connection()`, `describe_screen()`, `_create_json_completion()`, `answer_question()`, and `stream_action_with_pool()`.
  - `sanitize_error_message()` scrubs `AQ.*`, `AIza*`, `sk-*`, `Bearer`, and all loaded secrets.
- No REST endpoint exposes key values or key-management CRUD to the browser.

## 5. High-Resolution Latency & Benchmarking
- `app/core/latency.py` (`LatencyTracker`) records rolling `last_ms`, `median_ms`, `mean_ms`, `p95_ms`, and `p99_ms` using `time.perf_counter_ns()`.
- Failed provider requests never record `first_model_token_ms` or `command_completion_ms`, preventing error timeouts from contaminating model latency telemetry.
- `app/benchmarks/engine.py` (`POST /api/benchmark/pipeline`) compares Sequential vs Concurrent architectures using real MSS capture, real PIL change detection, real deterministic routing, and `asyncio` scheduling/cancellation under a disclosed controlled inference wait. Live provider benchmarking runs separately via `POST /api/benchmark/run`.

## 6. Verification & Safety Policy
- Risk tiers (`app/safety/policy.py`):
  - **Low:** App launching, window switching/min/max/restore/close, scrolling, web/folder/file opening, screen reading.
  - **Medium:** Clicks, typing (`type_text`), key presses, hotkeys, file edits/renames, form filling.
  - **High:** Deleting data, sending emails/messages, purchases, financial transfers, submissions, shell commands.
- High-risk and gated medium-risk actions pause on the dashboard approval queue before execution.
- `POST /api/control/stop` triggers immediate Emergency Stop (`INTERRUPTED` state, cancels active task, clears queue, stops TTS).
