import json
from pathlib import Path
import socket
import subprocess
import sys
import time
import urllib.request

ROOT = Path(r"C:\Users\Asus\Downloads\operation-theater-ai-windows\operation-theater-ai")
PYTHONW = ROOT / ".venv" / "Scripts" / "pythonw.exe"
LAUNCHER = ROOT / "backend" / "orbit_launcher.py"
BACKEND_DIR = ROOT / "backend"
PID_FILE = BACKEND_DIR / "data" / "orbit.pid"
HEALTH_URL = "http://127.0.0.1:8765/health"
SPA_URL = "http://127.0.0.1:8765/"


def get_health():
    try:
        with urllib.request.urlopen(HEALTH_URL, timeout=2.0) as r:
            return json.loads(r.read().decode("utf-8"))
    except Exception:
        return None


def wait_health(timeout=20.0, exclude_pid=None):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        h = get_health()
        if h and h.get("service") == "orbit" and h.get("status") == "ok":
            if exclude_pid is None or h.get("pid") != exclude_pid:
                return h
        time.sleep(0.4)
    return None


# Scenario 1: Launch via pythonw.exe (exact Desktop shortcut host!)
print("== Scenario 1: pythonw.exe shortcut launch ==")
launcher = subprocess.Popen([str(PYTHONW), str(LAUNCHER), "--no-ui"], cwd=str(BACKEND_DIR))
h1 = wait_health(20.0)
assert h1 is not None, "Backend failed to become healthy when launched via pythonw.exe!"
pid1 = h1["pid"]
print(f"PASS: Healthy via pythonw.exe -> PID={pid1}, version={h1['version']}, uptime={h1['uptime_s']}s")

with urllib.request.urlopen(SPA_URL, timeout=2.0) as r:
    body = r.read().decode("utf-8", errors="replace")
    assert r.status == 200 and "ORBIT" in body
print(f"PASS: Built SPA served at {SPA_URL} (HTTP 200, {len(body)} bytes)")

# Scenario 2: Duplicate launch reuses existing backend (no second instance)
print("\n== Scenario 2: Duplicate launcher singleton check ==")
dup = subprocess.run([str(PYTHONW), str(LAUNCHER), "--no-ui"], cwd=str(BACKEND_DIR), timeout=10.0)
h_after_dup = get_health()
assert dup.returncode == 0, f"Duplicate launcher exited {dup.returncode}"
assert h_after_dup and h_after_dup["pid"] == pid1, "Duplicate launch replaced healthy backend!"
print(f"PASS: Duplicate launcher exited 0; same backend PID={pid1} stayed alive.")

# Scenario 3: Simulate unexpected backend crash -> automatic recovery
print("\n== Scenario 3: Crash recovery ==")
subprocess.run(["taskkill", "/F", "/PID", str(pid1)], capture_output=True)
h2 = wait_health(20.0, exclude_pid=pid1)
assert h2 is not None, "Launcher did not recover backend after unexpected crash!"
pid2 = h2["pid"]
print(f"PASS: Backend auto-recovered after crash! Old PID={pid1} -> New PID={pid2}")

# Scenario 4: Clean shutdown releases port 8765 (no orphaned python)
print("\n== Scenario 4: Clean shutdown & port release ==")
launcher.terminate()
launcher.wait(timeout=8.0)
# Wait briefly for Windows socket teardown
for _ in range(10):
    if get_health() is None:
        break
    time.sleep(0.3)
assert get_health() is None, "Backend is still alive after launcher shutdown (orphan)!"
subprocess.run(["taskkill", "/F", "/PID", str(pid2)], capture_output=True)
time.sleep(0.4)
print("PASS: Backend stopped cleanly and port 8765 released.")

# Scenario 5: Non-ORBIT process occupying port 8765 -> clean exit code 2
print("\n== Scenario 5: Non-ORBIT port conflict detection ==")
blocker = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
blocker.bind(("127.0.0.1", 8765))
blocker.listen(1)
try:
    conflict = subprocess.run([str(ROOT / ".venv" / "Scripts" / "python.exe"), str(LAUNCHER), "--no-ui"], cwd=str(BACKEND_DIR), timeout=10.0)
    assert conflict.returncode == 2, f"Expected exit code 2 for port conflict, got {conflict.returncode}"
    print("PASS: Detected non-ORBIT process on port 8765 and exited cleanly with code 2.")
finally:
    blocker.close()

print("\nALL 5 LIVE LAUNCHER SCENARIOS PASSED!")
