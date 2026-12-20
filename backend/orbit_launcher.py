"""Production Windows backend process manager & launcher for ORBIT.

Root-cause protections built in:
1. Always spawns FastAPI/uvicorn using console python.exe (never pythonw.exe!)
   with CREATE_NO_WINDOW and redirected stdout/stderr to backend/data/backend.log.
   (Under pythonw.exe, sys.stdout/sys.stderr are None, which crashes uvicorn's
   logging formatter with AttributeError: 'NoneType' object has no attribute 'isatty'.)
2. Single-instance & port-conflict detection:
   - If a healthy ORBIT backend already responds on /health, opens the UI and exits cleanly.
   - If port 8765 is occupied by a non-ORBIT process, logs a clear error and exits.
3. Controlled crash recovery:
   - Monitors child process exit, logs exact exit code and crash tail.
   - Retries up to MAX_RESTARTS with backoff; resets counter after 60s healthy uptime.
   - Stops cleanly after MAX_RESTARTS instead of silently looping forever.
4. Clean shutdown:
   - Registers signal & atexit handlers to terminate the backend child gracefully
     so no orphaned Python process keeps port 8765 occupied.
"""
from __future__ import annotations

import atexit
import ctypes
from ctypes import wintypes
import json
import logging
from logging.handlers import RotatingFileHandler
import os
from pathlib import Path
import shutil
import signal
import socket
import subprocess
import sys
import time
import urllib.request
import webbrowser

BACKEND_DIR = Path(__file__).resolve().parent
ROOT_DIR = BACKEND_DIR.parent
DATA_DIR = BACKEND_DIR / "data"
DATA_DIR.mkdir(parents=True, exist_ok=True)

LAUNCHER_LOG = DATA_DIR / "orbit.log"
BACKEND_LOG = DATA_DIR / "backend.log"
PID_FILE = DATA_DIR / "orbit.pid"

HOST = "127.0.0.1"
PORT = 8765
URL = f"http://{HOST}:{PORT}"
MAX_RESTARTS = 3
HEALTHY_RESET_SECONDS = 60.0
CREATE_NO_WINDOW = 0x08000000 if os.name == "nt" else 0
JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE = 0x00002000
JobObjectExtendedLimitInformation = 9
LAUNCHER_MUTEX_NAME = "Local\\ORBIT_AI_LAUNCHER_MUTEX"


def _acquire_singleton_mutex() -> int | None:
    """Acquire a named Win32 mutex to prevent rapid double-clicks racing to bind port 8765."""
    if os.name != "nt":
        return None
    try:
        ERROR_ALREADY_EXISTS = 183
        k32 = ctypes.windll.kernel32
        k32.CreateMutexW.restype = wintypes.HANDLE
        handle = k32.CreateMutexW(None, False, LAUNCHER_MUTEX_NAME)
        if not handle:
            return None
        if k32.GetLastError() == ERROR_ALREADY_EXISTS:
            k32.CloseHandle(handle)
            return -1  # Another launcher already owns the mutex
        return int(handle)
    except Exception:
        return None


def _release_mutex(handle: int | None) -> None:
    if handle and handle > 0 and os.name == "nt":
        try:
            ctypes.windll.kernel32.CloseHandle(wintypes.HANDLE(handle))
        except Exception:
            pass


def _is_pid_alive(pid: int) -> bool:
    if pid <= 0:
        return False
    if os.name == "nt":
        try:
            PROCESS_QUERY_LIMITED_INFORMATION = 0x1000
            STILL_ACTIVE = 259
            k32 = ctypes.windll.kernel32
            k32.OpenProcess.restype = wintypes.HANDLE
            h = k32.OpenProcess(PROCESS_QUERY_LIMITED_INFORMATION, False, int(pid))
            if not h:
                return False
            try:
                code = wintypes.DWORD(0)
                if k32.GetExitCodeProcess(h, ctypes.byref(code)):
                    return int(code.value) == STILL_ACTIVE
                return True
            finally:
                k32.CloseHandle(h)
        except Exception:
            return False
    try:
        os.kill(pid, 0)
        return True
    except OSError:
        return False


def _cleanup_stale_pid_file() -> None:
    """Remove orbit.pid if it points to a dead/non-ORBIT process."""
    if not PID_FILE.exists():
        return
    try:
        raw = PID_FILE.read_text(encoding="utf-8").strip()
        if not raw:
            PID_FILE.unlink()
            return
        if raw.startswith("{"):
            data = json.loads(raw)
            pids = [int(data.get("launcher_pid") or 0), int(data.get("backend_pid") or 0)]
        else:
            pids = [int(raw)]
        if not any(_is_pid_alive(p) for p in pids if p > 0):
            log.info("Removed stale orbit.pid (dead PID(s): %s)", pids)
            PID_FILE.unlink()
    except Exception:
        try:
            PID_FILE.unlink()
        except OSError:
            pass


class _IO_COUNTERS(ctypes.Structure):
    _fields_ = [(n, ctypes.c_uint64) for n in ("ReadOperationCount", "WriteOperationCount", "OtherOperationCount", "ReadTransferCount", "WriteTransferCount", "OtherTransferCount")]


class _JOBOBJECT_BASIC_LIMIT_INFORMATION(ctypes.Structure):
    _fields_ = [
        ("PerProcessUserTimeLimit", ctypes.c_int64),
        ("PerJobUserTimeLimit", ctypes.c_int64),
        ("LimitFlags", wintypes.DWORD),
        ("MinimumWorkingSetSize", ctypes.c_size_t),
        ("MaximumWorkingSetSize", ctypes.c_size_t),
        ("ActiveProcessLimit", wintypes.DWORD),
        ("Affinity", ctypes.c_size_t),
        ("PriorityClass", wintypes.DWORD),
        ("SchedulingClass", wintypes.DWORD),
    ]


class _JOBOBJECT_EXTENDED_LIMIT_INFORMATION(ctypes.Structure):
    _fields_ = [
        ("BasicLimitInformation", _JOBOBJECT_BASIC_LIMIT_INFORMATION),
        ("IoInfo", _IO_COUNTERS),
        ("ProcessMemoryLimit", ctypes.c_size_t),
        ("JobMemoryLimit", ctypes.c_size_t),
        ("PeakProcessMemoryUsed", ctypes.c_size_t),
        ("PeakJobMemoryUsed", ctypes.c_size_t),
    ]


def _create_kill_on_close_job() -> int | None:
    """Create a Windows Job Object so the OS kernel kills child uvicorn if launcher terminates for any reason."""
    if os.name != "nt":
        return None
    try:
        k32 = ctypes.windll.kernel32
        k32.CreateJobObjectW.restype = wintypes.HANDLE
        k32.SetInformationJobObject.argtypes = [wintypes.HANDLE, ctypes.c_int, ctypes.c_void_p, wintypes.DWORD]
        k32.AssignProcessToJobObject.argtypes = [wintypes.HANDLE, wintypes.HANDLE]
        job = k32.CreateJobObjectW(None, None)
        if not job:
            return None
        info = _JOBOBJECT_EXTENDED_LIMIT_INFORMATION()
        info.BasicLimitInformation.LimitFlags = JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE
        ok = k32.SetInformationJobObject(job, JobObjectExtendedLimitInformation, ctypes.byref(info), ctypes.sizeof(info))
        if not ok:
            k32.CloseHandle(job)
            return None
        return int(job)
    except Exception:
        return None


def _assign_pid_to_job(job: int | None, pid: int) -> None:
    if not job or os.name != "nt":
        return
    try:
        PROCESS_SET_QUOTA = 0x0100
        PROCESS_TERMINATE = 0x0001
        k32 = ctypes.windll.kernel32
        k32.OpenProcess.restype = wintypes.HANDLE
        handle = k32.OpenProcess(PROCESS_SET_QUOTA | PROCESS_TERMINATE, False, int(pid))
        if handle:
            try:
                k32.AssignProcessToJobObject(wintypes.HANDLE(job), handle)
            finally:
                k32.CloseHandle(handle)
    except Exception:
        pass


def _setup_logging() -> logging.Logger:
    logger = logging.getLogger("orbit.launcher")
    logger.setLevel(logging.INFO)
    logger.handlers.clear()
    formatter = logging.Formatter("%(asctime)s [%(levelname)s] %(message)s")
    fh = RotatingFileHandler(LAUNCHER_LOG, maxBytes=1_048_576, backupCount=2, encoding="utf-8")
    fh.setFormatter(formatter)
    logger.addHandler(fh)
    # Only attach a console handler if stdout actually exists (it is None under pythonw.exe!).
    if sys.stdout is not None and hasattr(sys.stdout, "write"):
        sh = logging.StreamHandler(sys.stdout)
        sh.setFormatter(formatter)
        logger.addHandler(sh)
    return logger


log = _setup_logging()


def _resolve_python_exe() -> Path:
    """Resolve the venv console python.exe (NEVER pythonw.exe for uvicorn child!)."""
    candidates = [
        ROOT_DIR / ".venv" / "Scripts" / "python.exe",
        Path(sys.executable).with_name("python.exe"),
        Path(sys.executable),
    ]
    for path in candidates:
        if path.exists() and path.name.lower() != "pythonw.exe":
            return path
    return Path(sys.executable)


def is_port_in_use(host: str = HOST, port: int = PORT) -> bool:
    """Atomic check whether a TCP port is already bound on Windows/POSIX."""
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        if os.name == "nt" and hasattr(socket, "SO_EXCLUSIVEADDRUSE"):
            sock.setsockopt(socket.SOL_SOCKET, socket.SO_EXCLUSIVEADDRUSE, 1)
        try:
            sock.bind((host, port))
            return False
        except OSError:
            return True


def check_orbit_health(timeout: float = 2.0) -> dict | None:
    """Return parsed JSON health payload if ORBIT backend is healthy, else None."""
    try:
        with urllib.request.urlopen(f"{URL}/health", timeout=timeout) as resp:
            if resp.status != 200:
                return None
            data = json.loads(resp.read().decode("utf-8", errors="replace"))
            if isinstance(data, dict) and data.get("service") == "orbit" and data.get("status") == "ok":
                return data
            return None
    except Exception:
        return None


def wait_for_health(proc: subprocess.Popen[bytes] | None, timeout: float = 25.0) -> dict | None:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if proc is not None and proc.poll() is not None:
            return None
        info = check_orbit_health(timeout=1.5)
        if info is not None:
            return info
        time.sleep(0.35)
    return None


def open_desktop_window() -> None:
    """Open ORBIT in standalone Edge/Chrome --app mode (no browser tabs/address bar)."""
    for exe in (
        shutil.which("msedge"),
        r"C:\Program Files (x86)\Microsoft\Edge\Application\msedge.exe",
        shutil.which("chrome"),
        r"C:\Program Files\Google\Chrome\Application\chrome.exe",
    ):
        if exe and Path(exe).exists():
            subprocess.Popen([exe, f"--app={URL}"], close_fds=True)
            log.info("Opened desktop app window via %s", exe)
            return
    webbrowser.open(URL, new=1)
    log.info("Opened ORBIT in default browser at %s", URL)


def _write_pid(launcher_pid: int, backend_stub_pid: int, backend_pid: int | None = None) -> None:
    try:
        payload = {
            "launcher_pid": launcher_pid,
            "backend_stub_pid": backend_stub_pid,
            "backend_pid": backend_pid or backend_stub_pid,
            "url": URL,
            "updated_at": time.time(),
        }
        PID_FILE.write_text(json.dumps(payload, indent=2), encoding="utf-8")
    except OSError:
        pass


def _clear_pid() -> None:
    try:
        if PID_FILE.exists():
            PID_FILE.unlink()
    except OSError:
        pass


def _tail_backend_log(lines: int = 12) -> str:
    try:
        if not BACKEND_LOG.exists():
            return ""
        content = BACKEND_LOG.read_text(encoding="utf-8", errors="replace").splitlines()
        return "\n".join(content[-lines:])
    except OSError:
        return ""


class OrbitProcessManager:
    def __init__(self, open_ui: bool = True, max_restarts: int = MAX_RESTARTS) -> None:
        self.open_ui = open_ui
        self.max_restarts = max_restarts
        self.python_exe = _resolve_python_exe()
        self.child: subprocess.Popen[bytes] | None = None
        self.job_handle: int | None = _create_kill_on_close_job()
        self.mutex_handle: int | None = None
        self.log_handle = None
        self.stopping = False
        self.shutdown_reason = "normal"
        self._opened_ui = False
        self._owns_pid_file = False

    def shutdown(self, reason: str | None = None) -> None:
        if self.stopping:
            return
        self.stopping = True
        if reason:
            self.shutdown_reason = reason
        child = self.child
        if child is not None and child.poll() is None:
            log.info("Shutting down ORBIT backend (PID %s, reason=%s)...", child.pid, self.shutdown_reason)
            try:
                child.terminate()
                child.wait(timeout=6.0)
            except subprocess.TimeoutExpired:
                log.warning("Backend did not exit gracefully; killing PID %s.", child.pid)
                child.kill()
                try:
                    child.wait(timeout=3.0)
                except Exception:
                    pass
            except Exception as exc:
                log.warning("Error during backend shutdown: %s", exc)
        if self.log_handle is not None:
            try:
                self.log_handle.close()
            except Exception:
                pass
            self.log_handle = None
        if self.job_handle is not None and os.name == "nt":
            try:
                ctypes.windll.kernel32.CloseHandle(wintypes.HANDLE(self.job_handle))
            except Exception:
                pass
            self.job_handle = None
        _release_mutex(self.mutex_handle)
        self.mutex_handle = None
        if self._owns_pid_file:
            _clear_pid()
        log.info("ORBIT launcher shutdown complete (reason=%s).", self.shutdown_reason)

    def _spawn_backend(self) -> subprocess.Popen[bytes]:
        if self.log_handle is None or self.log_handle.closed:
            self.log_handle = BACKEND_LOG.open("ab")
        header = f"\n--- ORBIT backend start {time.strftime('%Y-%m-%d %H:%M:%S')} ({self.python_exe}) ---\n"
        self.log_handle.write(header.encode("utf-8"))
        self.log_handle.flush()

        cmd = [
            str(self.python_exe),
            "-m", "uvicorn", "app.main:app",
            "--host", HOST,
            "--port", str(PORT),
            "--no-use-colors",
        ]
        env = os.environ.copy()
        env["PYTHONUNBUFFERED"] = "1"
        env["PYTHONIOENCODING"] = "utf-8"

        proc = subprocess.Popen(
            cmd,
            cwd=str(BACKEND_DIR),
            env=env,
            stdin=subprocess.DEVNULL,
            stdout=self.log_handle,
            stderr=subprocess.STDOUT,
            creationflags=CREATE_NO_WINDOW,
        )
        _assign_pid_to_job(self.job_handle, proc.pid)
        _write_pid(os.getpid(), proc.pid)
        self._owns_pid_file = True
        log.info("Spawned ORBIT backend stub PID %s on %s", proc.pid, URL)
        return proc

    def run(self) -> int:
        # 0. Clean up any stale PID file left behind by a hard crash/power loss.
        _cleanup_stale_pid_file()

        # 1. Check port occupancy first (atomic & instant on cold start).
        if is_port_in_use(HOST, PORT):
            existing = check_orbit_health(timeout=1.5)
            if existing is not None:
                self.shutdown_reason = "reused_existing_backend"
                log.info("Healthy ORBIT backend already running (PID %s, v%s).", existing.get("pid"), existing.get("version"))
                if self.open_ui:
                    open_desktop_window()
                return 0
            self.shutdown_reason = "port_conflict"
            log.error("Port %s:%d is already occupied by a non-ORBIT process. Close that process and retry.", HOST, PORT)
            return 2

        # 2. Acquire named mutex so simultaneous double-clicks cannot race to bind port 8765.
        mutex = _acquire_singleton_mutex()
        if mutex == -1:
            self.shutdown_reason = "launcher_mutex_held"
            log.info("Another ORBIT launcher is already starting; waiting for /health...")
            ready = wait_for_health(None, timeout=15.0)
            if ready is not None and self.open_ui:
                open_desktop_window()
            return 0 if ready is not None else 1
        self.mutex_handle = mutex

        if not self.python_exe.exists():
            self.shutdown_reason = "missing_python"
            log.error("Python interpreter not found at %s", self.python_exe)
            return 3

        atexit.register(self.shutdown)
        for sig_name in ("SIGINT", "SIGTERM"):
            sig = getattr(signal, sig_name, None)
            if sig is not None:
                signal.signal(sig, lambda s, _f: self.shutdown(reason=f"signal_{s}"))

        restarts = 0
        while not self.stopping and restarts <= self.max_restarts:
            started_at = time.monotonic()
            try:
                self.child = self._spawn_backend()
            except Exception as exc:
                log.exception("Failed to start backend process: %s", exc)
                restarts += 1
                time.sleep(min(2.0 * restarts, 8.0))
                continue

            health = wait_for_health(self.child, timeout=25.0)
            if health is not None:
                real_pid = int(health.get("pid") or self.child.pid)
                _write_pid(os.getpid(), self.child.pid, real_pid)
                log.info("Backend healthy (PID %s, version %s).", real_pid, health.get("version"))
                if self.open_ui and not self._opened_ui:
                    open_desktop_window()
                    self._opened_ui = True
            elif not self.stopping:
                log.warning("Backend failed /health startup check. Tail:\n%s", _tail_backend_log(12))

            # Wait until child exits or launcher shuts down.
            while not self.stopping and self.child.poll() is None:
                time.sleep(0.5)

            if self.stopping:
                break

            exit_code = self.child.returncode
            uptime = time.monotonic() - started_at
            if uptime >= HEALTHY_RESET_SECONDS:
                restarts = 0
            if exit_code == 0:
                self.shutdown_reason = "backend_exited_0"
                log.info("Backend exited cleanly (code 0).")
                break

            restarts += 1
            tail = _tail_backend_log(12)
            log.error(
                "Backend crashed (exit code %s after %.1fs). Restart %d/%d.\n%s",
                exit_code, uptime, restarts, self.max_restarts, tail,
            )
            if restarts > self.max_restarts:
                self.shutdown_reason = "max_restarts_reached"
                log.error("Max restart limit (%d) reached. Stopping recovery loop.", self.max_restarts)
                return 1
            time.sleep(min(1.5 * restarts, 6.0))

        return 0


def main() -> int:
    def _log_uncaught(exc_type, exc_value, exc_tb):
        log.critical("Uncaught launcher exception", exc_info=(exc_type, exc_value, exc_tb))
    sys.excepthook = _log_uncaught

    open_ui = "--no-ui" not in sys.argv
    log.info("Starting ORBIT launcher (pid=%s, python=%s, open_ui=%s)...", os.getpid(), sys.executable, open_ui)
    manager = OrbitProcessManager(open_ui=open_ui)
    try:
        return manager.run()
    finally:
        manager.shutdown()


if __name__ == "__main__":
    raise SystemExit(main())
