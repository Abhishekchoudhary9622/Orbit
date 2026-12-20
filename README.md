<div align="center">

# ORBIT — Operation Theater AI

**Real-Time, Voice-First Concurrent Computer-Use AI Agent for Windows**

*Built for the **Scogo AI Engineering Challenge***

![Platform](https://img.shields.io/badge/Platform-Windows%2010%20%7C%2011-0078D6?style=flat-square&logo=windows)
![Backend](https://img.shields.io/badge/Backend-FastAPI%20%2B%20Python%203.11%2B-009688?style=flat-square&logo=fastapi)
![Frontend](https://img.shields.io/badge/Frontend-React%2018%20%2B%20TypeScript%20%2B%20Three.js-3178C6?style=flat-square&logo=react)
![ASR](https://img.shields.io/badge/Voice-Faster--Whisper%20%2B%20Local%20TTS-7C3AED?style=flat-square)
![Tests](https://img.shields.io/badge/Backend%20Tests-48%20Passed-10B981?style=flat-square)
![Privacy](https://img.shields.io/badge/Privacy-Local--First%20%7C%20Zero%20Cloud%20Audio-0EA5E9?style=flat-square)

</div>

---

**ORBIT** transforms the traditional blocking computer-use agent loop (`capture → wait for model → click → repeat`) into a **four-loop concurrent, event-driven Windows desktop assistant** with a **Siri-style local wake-word experience** (`"Hey ORBIT"`), deterministic local routing, real live desktop preview, backend-only multi-key Gemini failover, monotonic latency instrumentation, strict action safety checks, and a reactive **3D ORBIT Core**.

---

## Key Capabilities

| Area | What ORBIT Does |
|---|---|
| **Four Concurrent Loops** | Runs **Observe**, **Listen**, **Infer**, and **Execute** asynchronously with bounded latest-frame-wins buffers—never blocking screen observation during speech recognition or AI inference. |
| **Hands-Free Wake Word (`"Hey ORBIT"`)** | Single `sounddevice` stream + adaptive VAD + local Faster-Whisper (`base.en`, `int8`). Instant local chime + TTS acknowledgment (`"Hmm?"`, `"Yes?"`, `"I'm listening."`), one-breath commands (`"Hey ORBIT, open Notepad"`), and a `12s` multi-turn follow-up window without repeating the wake phrase. Zero continuous audio sent to cloud APIs. |
| **Local-First Command Routing** | Launches discovered Windows apps, switches/minimizes/maximizes/restores/closes live windows, searches files/folders, scrolls, and opens websites **in `< 1 ms` routing latency**—even when cloud APIs are offline or rate-limited. |
| **Live Desktop Preview & Awareness** | Real MSS desktop capture with `64×36` luma diff change detection, active-window `HWND` tracking, adaptive FPS, and opt-in local WebSocket JPEG streaming (**Start Preview / Pause Preview / Stop Observation**). Zero screenshots persisted to disk. |
| **Multi-Key Gemini Failover (Backend-Only)** | `GeminiKeyManager` loads `GEMINI_API_KEY_1..N` (plus `MODEL_API_KEY` fallback) exclusively from backend environment variables with round-robin selection, per-key cooldowns, `Retry-After` handling, sequential single-hop failover, and strict log/error secret redaction (`AQ.*`, `AIza*`, `sk-*`, `Bearer`). |
| **Safety, Freshness & Verification** | `asyncio.Lock` execution mutex, frame-age and **active-window `HWND` mismatch rejection**, target-region pixel stability checks, risk tiers (`low` / `medium` / `high`) with approval queue, post-action verification, and instant **Emergency Stop**. |
| **3D ORBIT Core** | Lightweight React Three Fiber / Three.js orb reacting strictly to real backend `conversation_state` and `agent_phase` events (with WebGL fallback and `prefers-reduced-motion` support). |
| **Windows Desktop Lifecycle** | `orbit_launcher.py` spawns FastAPI headlessly (`CREATE_NO_WINDOW`), enforces single-instance mutex (`Local\ORBIT_AI_LAUNCHER_MUTEX`), detects stale PIDs and port conflicts, auto-recovers from crashes, and cleans up via Win32 Job Object (`JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE`). |

---

## System Architecture

```mermaid
flowchart TB
    subgraph OS["Windows Desktop Environment"]
        SCR["MSS Screen Capture<br/>+ Win32 Active HWND"]
        MIC["Single Microphone Stream<br/>(sounddevice PCM 16 kHz)"]
        SPK["Local TTS + Chimes<br/>(System.Speech + winsound)"]
        WIN["Windows APIs / Discovery<br/>/ UI Automation / PyAutoGUI"]
    end

    subgraph Runtime["Concurrent Runtime State (Bounded & Versioned)"]
        BUF["Latest-Frame Buffer<br/>(Ring=12, Rev, HWND, Mono TS)"]
        INT["Intent Snapshot<br/>(version, requires_vision)"]
        FSM["12-State ConversationTracker<br/>(follow-up window + echo guard)"]
        LAT["LatencyTracker<br/>(perf_counter_ns p50/p95/p99)"]
    end

    subgraph Loops["Four Independent Async Loops"]
        L1["1. OBSERVE<br/>Adaptive FPS + PIL luma diff<br/>Window-change trigger"]
        L2["2. LISTEN<br/>Adaptive VAD + Noise Floor<br/>Local Wake + Faster-Whisper"]
        L3["3. INFER<br/>Deterministic Local Router<br/>Streaming JSON + Cancel"]
        L4["4. EXECUTE<br/>Mutex + Stale HWND/Region<br/>Risk Policy + Verify"]
    end

    subgraph Cloud["Backend-Only AI Layer"]
        KM["GeminiKeyManager<br/>GEMINI_API_KEY_1..N<br/>Round-robin + Cooldown + Failover"]
    end

    subgraph UI["ORBIT Desktop Web UI (127.0.0.1:8765)"]
        DECK["Command Deck + 3D ORBIT Core<br/>Live Desktop Preview"]
        ACT["Activity & History"]
        VOICE["Voice & Privacy"]
        BENCH["Performance & Benchmarks"]
    end

    SCR --> L1 --> BUF
    MIC --> L2 --> INT
    L2 <--> FSM
    L2 --> SPK
    INT --> L3
    BUF --> L3
    L3 -->|"Local route (0 cloud calls)"| L4
    L3 -->|"Vision / complex reasoning"| KM
    KM -.->|"Streamed action JSON"| L4
    L4 --> WIN
    L4 --> SPK
    L1 & L2 & L3 & L4 --> LAT
    Runtime <-->|"REST + WebSocket"| UI
```

---

## Sequential Baseline vs. Concurrent ORBIT

```mermaid
sequenceDiagram
    participant U as User / Desktop
    participant S as Sequential Baseline
    participant O as ORBIT (Concurrent)

    Note over U,S: Sequential: blocks on every step
    U->>S: Voice command + desktop change
    S->>S: Capture screenshot
    S->>S: Wait full cloud response (even for local apps)
    S->>S: Blindly execute (risks stale coordinates)

    Note over U,O: Concurrent: Observe + Listen + Infer + Execute run in parallel
    par Continuous Observation
        U-->>O: Screen changes continuously update latest frame
    and Continuous Voice
        U->>O: "Hey ORBIT" -> local chime + "Hmm?"
        U->>O: "Open Notepad"
    end
    O->>O: Local router (< 1 ms, 0 cloud calls)
    O->>U: Launches Notepad & verifies (observation never paused)
    opt Vision Command Interrupted
        U->>O: New instruction mid-inference
        O->>O: Cancels stale Gemini stream & rejects stale HWND/frame
    end
```

---

## 12-State Wake-Word & Conversation State Machine

```mermaid
stateDiagram-v2
    [*] --> STANDBY
    STANDBY --> WAKE_DETECTED: Local wake match ("Hey ORBIT")
    WAKE_DETECTED --> ACKNOWLEDGING: Wake-only phrase (chime + local TTS)
    WAKE_DETECTED --> LISTENING: One-breath command ("Hey ORBIT, ...")
    ACKNOWLEDGING --> LISTENING: Ready (echo guard active)
    LISTENING --> TRANSCRIBING: VAD speech-end detected
    TRANSCRIBING --> UNDERSTANDING: Local Faster-Whisper complete
    UNDERSTANDING --> EXECUTING: Local deterministic route (< 1 ms)
    UNDERSTANDING --> PLANNING: Vision / multi-step task
    PLANNING --> EXECUTING: Validated step ready
    EXECUTING --> VERIFYING: OS action complete
    VERIFYING --> RESPONDING: Success chime + concise TTS
    RESPONDING --> LISTENING: 12s follow-up window active
    LISTENING --> STANDBY: Silence timeout or Privacy Mute
    TRANSCRIBING --> STANDBY: Non-wake ambient noise ignored
    EXECUTING --> INTERRUPTED: Emergency Stop / barge-in
    EXECUTING --> ERROR: Failure / rejected safety check
    INTERRUPTED --> STANDBY
    ERROR --> LISTENING
```

---

## Measured Performance & Benchmark Results

All numbers below were measured directly on this Windows machine (not hardcoded).

### 1. Architecture Benchmark (`POST /api/benchmark/pipeline`)
*Disclosure: Uses **real** MSS Windows screen capture, PIL change detection, deterministic local routing, and `asyncio` scheduling/cancellation across 8 mixed desktop scenarios (4 local + 4 vision/interrupted), with a **fixed `120 ms` simulated cloud inference wait** so both architectures run identical repeatable workloads without API quota noise.*

| Metric | Sequential Baseline | Concurrent ORBIT |
|---|---:|---:|
| Median latency (`p50`) | `186.1 ms` | **`51.58 ms`** (`-72.3%`) |
| `p95` latency | `194.29 ms` | **`82.63 ms`** |
| `p99` latency | `194.29 ms` | **`82.63 ms`** |
| Stale frames rejected | `0` | **`1`** |
| Superseded inferences cancelled | `0` | **`2`** |

### 2. Real Live Windows Stage Timings (`GET /api/telemetry/latency`)

| Stage | `p50` | `p95` | Samples |
|---|---:|---:|---:|
| `screen_capture_ms` (1920×1080 MSS) | `35.94 ms` | `53.1 ms` | `120` |
| `change_detection_ms` (PIL `64×36` luma diff) | `18.66 ms` | `23.17 ms` | `120` |
| `intent_classification_ms` (local router) | `0.06 ms` | `1.68 ms` | `8` |
| `os_execution_ms` (local Win32 ops) | `195.23 ms` | `1028.58 ms` | `6` |
| Faster-Whisper ASR (`base.en`, synthesized WAV) | `1,756.2 ms` | — | `1` |
| Live Gemini text probe (`gemini-3.8-flash`) | `3,694.9 ms` | — | `1` (`HTTP 200`) |

> Failed provider calls never contaminate `first_model_token_ms` or `command_completion_ms`. Live Gemini latency depends on upstream network and project quota availability.

---

## Repository Structure

```text
Orbit/
├── assets/
│   └── ORBIT.ico                    # Windows app & shortcut icon
├── backend/
│   ├── orbit_launcher.py            # Single-instance launcher, Job Object, crash recovery
│   ├── requirements.txt             # Python dependencies
│   ├── .env.example                 # Safe configuration template (copy to .env)
│   ├── app/
│   │   ├── main.py                  # FastAPI REST + WebSocket server + SPA host
│   │   ├── config.py                # Typed Pydantic settings
│   │   ├── audio/
│   │   │   ├── capture.py           # Single sounddevice stream + device enumeration
│   │   │   ├── transcriber.py       # Adaptive VAD, echo guard, Faster-Whisper, barge-in
│   │   │   ├── wake_engine.py       # Local wake-word matcher & 12-state ConversationTracker
│   │   │   └── tts.py               # Windows SpeechSynthesizer + synthesized winsound chimes
│   │   ├── perception/screen.py     # Adaptive MSS capture & PIL change detection
│   │   ├── inference/
│   │   │   ├── agent.py             # Concurrent streaming inference loop + cancellation
│   │   │   ├── action_parser.py     # Incremental JSON action parser & validator
│   │   │   └── model_client.py      # OpenAI-compat Gemini client + secret redaction
│   │   ├── providers/
│   │   │   ├── gemini_pool.py       # GeminiKeyManager (GEMINI_API_KEY_1..N failover)
│   │   │   ├── manager.py           # CircuitBreaker & QuotaBudget
│   │   │   ├── ollama.py            # Optional local Ollama client
│   │   │   └── tinyfish.py          # Optional TinyFish browser client
│   │   ├── routing/router.py        # Deterministic local intent router + follow-ups
│   │   ├── discovery/registry.py    # Dynamic Windows app/shortcut/process discovery
│   │   ├── automation/              # Win32 window control, UIA & browser helpers
│   │   ├── execution/runner.py      # Mutex-locked validated action executor
│   │   ├── tasks/engine.py          # Task lifecycle, verification & chime/TTS feedback
│   │   ├── safety/policy.py         # Low / medium / high risk classification
│   │   ├── security/                # DPAPI vault, Credential Manager & audit logger
│   │   ├── core/                    # RuntimeState, EventHub & monotonic LatencyTracker
│   │   └── benchmarks/              # Local pipeline & live model benchmark harness
│   └── tests/                       # 48 automated pytest unit & integration tests
├── frontend/
│   └── src/
│       ├── App.tsx                  # 4-page workspace (Command Deck, Activity, Voice, Benchmarks)
│       ├── components/OrbitCore.tsx # Reactive 3D Three.js / R3F ORBIT Core
│       ├── components/OrbitCoreWrapper.tsx # Lazy loader, WebGL fallback, reduced-motion
│       ├── types.ts                 # Shared TypeScript contracts
│       └── styles.css               # Dark operations workspace styling
├── docs/                            # Architecture, installation & implementation notes
└── scripts/                         # Pure-ASCII PowerShell 5.1+ installer & helpers
```

---

## Quick Start (Windows)

### Prerequisites
- Windows 10 or 11 desktop session
- Python 3.11+
- Node.js 20+ (only to rebuild the frontend)
- Working microphone (optional for typed commands)

### 1. Configure Backend Environment (Optional for Local Commands)
Copy `backend/.env.example` to `backend/.env` and add your Gemini key(s). Local Windows automation (`Open Notepad`, `Minimize`, `Maximize`, `Restore`, `Close`, folder/file search, browser launch) works **without any API key**.

```ini
MODEL_API_BASE_URL=https://generativelanguage.googleapis.com/v1beta/openai/
MODEL_NAME=gemini-3.8-flash

# Backend-only multi-key rotation & failover (never exposed to frontend or URLs)
GEMINI_API_KEY_1=your_first_key_here
GEMINI_API_KEY_2=your_second_key_here
GEMINI_API_KEY_3=your_third_key_here
```

> **Note:** Multiple API keys improve failover resilience; they do *not* guarantee additional quota when keys share the same Google Cloud project limits.

### 2. Install & Launch
```powershell
# Automated setup + Desktop & Start Menu shortcuts (PowerShell 5.1+ compatible)
powershell -ExecutionPolicy Bypass -File scripts\install-orbit.ps1

# Optional: auto-launch on Windows sign-in
powershell -ExecutionPolicy Bypass -File scripts\install-orbit.ps1 -RunOnStartup
```

Launch ORBIT via the **ORBIT** Desktop shortcut. It starts FastAPI silently in the background and opens the standalone desktop UI at `http://127.0.0.1:8765/`.

### 3. Local Tests & Build
```powershell
# Backend test suite (48 tests)
cd backend
..\.venv\Scripts\python.exe -m pytest -v

# Frontend TypeScript check & production build
cd ..\frontend
npm install
npm run build
```

---

## Security & Privacy Model
- **Zero key exposure:** Gemini credentials live exclusively in backend environment variables (or optional Windows DPAPI storage) and are sent strictly in backend authentication headers—never in URLs, query parameters, frontend code, `localStorage`, WebSockets, REST responses, or logs. `sanitize_error_message()` scrubs `AQ.*`, `AIza*`, `sk-*`, `Bearer`, and all loaded keys.
- **No secret commits:** `.gitignore` blocks `.env`, `backend/data/`, `*.dpapi`, logs, PID files, and ZIP archives.
- **Local-only audio & screen defaults:** Microphone stays closed until permission is explicitly granted; **Privacy Mute** immediately closes the stream and stops wake-word detection. Screenshots stay in memory only and are never saved to disk.
- **Risk-gated execution:** Destructive, financial, communication, and submission operations require explicit approval. **Emergency Stop** immediately cancels active work and clears the action queue. No arbitrary shell execution from model output.

---

## Known Limitations
- **Live Gemini quota:** Upstream `HTTP 429` / `504` responses depend on Google Cloud project quota and network availability; ORBIT handles them gracefully while local commands keep working.
- **Wake-word latency:** Uses already-loaded local Faster-Whisper (`base.en`, `int8`) gated by adaptive VAD (zero extra downloads, configurable wake phrases) rather than a dedicated tiny neural KWS binary; detection runs in ~`0.4–1.8s` depending on CPU load.
- **Windows foreground focus lock:** Launching or focusing an already-open app from a background process can occasionally be restricted by Windows' `SetForegroundWindow` policy.
- **Recursive live preview:** When the browser tab displaying **Live desktop preview** sits on the captured monitor, MSS naturally captures it. Use **Pause Preview** (local observation stays active) or place the window on a secondary monitor.

---

## License & Documentation
- Detailed architecture notes: [docs/ARCHITECTURE.md](docs/ARCHITECTURE.md)
- Installation guide: [docs/INSTALLATION.md](docs/INSTALLATION.md)
- Optional local Ollama setup: [docs/OLLAMA_OPTIONAL_SETUP.md](docs/OLLAMA_OPTIONAL_SETUP.md)
