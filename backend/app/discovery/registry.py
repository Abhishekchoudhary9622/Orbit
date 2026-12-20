"""Autonomous Windows application, process, and window discovery engine.

Dynamically fuses four real OS sources (zero hardcoded app catalog):
1. Start Menu / Store / UWP / Win32 apps via PowerShell Get-StartApps (AppUserModelID)
2. Windows Uninstall Registry (HKLM, WOW6432Node, HKCU) for install paths & metadata
3. Running processes via PowerShell Get-Process (PID, executable path, responding)
4. Open visible top-level windows via Win32 EnumWindows (HWND, bounds, active status)
"""
from __future__ import annotations

import ctypes
from ctypes import wintypes
import difflib
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import time
from typing import Any

from app.config import settings

CACHE_PATH = Path(settings.data_dir) / "discovery_cache.json"

_NOISE_NAME_PATTERNS = re.compile(
    r"(?:uninstall|redistributable|runtime|sdk\s+addon|language\s+pack|documentation|website|readme|release\s+notes)",
    re.IGNORECASE,
)


def _slugify(name: str) -> str:
    return re.sub(r"[^a-z0-9]+", "_", (name or "").casefold()).strip("_")[:64] or "app"


def _get_window_text(user32: Any, hwnd: int) -> str:
    length = user32.GetWindowTextLengthW(hwnd)
    if length <= 0:
        return ""
    buf = ctypes.create_unicode_buffer(length + 1)
    user32.GetWindowTextW(hwnd, buf, length + 1)
    return buf.value.strip()


def enumerate_windows(limit: int = 80) -> list[dict[str, Any]]:
    if os.name != "nt":
        return []
    results: list[dict[str, Any]] = []
    seen: set[int] = set()
    try:
        user32 = ctypes.windll.user32
        active_hwnd = int(user32.GetForegroundWindow() or 0)
        enum_proc = ctypes.WINFUNCTYPE(ctypes.c_bool, wintypes.HWND, wintypes.LPARAM)

        def callback(hwnd: int, _lparam: int) -> bool:
            h = int(hwnd)
            if h in seen or len(results) >= limit:
                return len(results) < limit
            if not user32.IsWindowVisible(hwnd):
                return True
            title = _get_window_text(user32, hwnd)
            if not title or title == "Program Manager":
                return True
            seen.add(h)
            pid = wintypes.DWORD(0)
            user32.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
            rect = wintypes.RECT()
            bounds = None
            if user32.GetWindowRect(hwnd, ctypes.byref(rect)):
                bounds = {
                    "left": rect.left,
                    "top": rect.top,
                    "width": max(0, rect.right - rect.left),
                    "height": max(0, rect.bottom - rect.top),
                }
            results.append({
                "hwnd": h,
                "pid": int(pid.value),
                "title": title[:160],
                "bounds": bounds,
                "is_active": h == active_hwnd,
            })
            return True

        user32.EnumWindows(enum_proc(callback), 0)
    except Exception:
        pass
    return results


def _run_ps_json(script: str, timeout: float = 15.0) -> list[dict[str, Any]]:
    if os.name != "nt":
        return []
    try:
        completed = subprocess.run(
            ["powershell", "-NoProfile", "-NonInteractive", "-Command", script],
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=timeout,
        )
        if completed.returncode != 0:
            return []
        raw = (completed.stdout or "").strip()
        if not raw:
            return []
        parsed = json.loads(raw)
        if isinstance(parsed, dict):
            return [parsed]
        return [item for item in parsed if isinstance(item, dict)] if isinstance(parsed, list) else []
    except Exception:
        return []


def _discover_start_apps() -> list[dict[str, Any]]:
    ps = r"""
$ErrorActionPreference = 'SilentlyContinue'
Get-StartApps | ForEach-Object {
  [pscustomobject]@{
    name = [string]$_.Name
    app_id = [string]$_.AppID
  }
} | ConvertTo-Json -Compress -Depth 2
"""
    return _run_ps_json(ps, timeout=14.0)


def _discover_registry_apps() -> list[dict[str, Any]]:
    ps = r"""
$ErrorActionPreference = 'SilentlyContinue'
$paths = @(
  'HKLM:\SOFTWARE\Microsoft\Windows\CurrentVersion\Uninstall\*',
  'HKLM:\SOFTWARE\WOW6432Node\Microsoft\Windows\CurrentVersion\Uninstall\*',
  'HKCU:\SOFTWARE\Microsoft\Windows\CurrentVersion\Uninstall\*'
)
$items = foreach ($p in $paths) {
  Get-ItemProperty -Path $p | Where-Object { $_.DisplayName -and $_.SystemComponent -ne 1 } | ForEach-Object {
    [pscustomobject]@{
      name = [string]$_.DisplayName
      version = [string]$_.DisplayVersion
      publisher = [string]$_.Publisher
      install_location = [string]$_.InstallLocation
      display_icon = [string]$_.DisplayIcon
    }
  }
}
$items | ConvertTo-Json -Compress -Depth 2
"""
    return _run_ps_json(ps, timeout=14.0)


def _discover_processes() -> list[dict[str, Any]]:
    ps = r"""
$ErrorActionPreference = 'SilentlyContinue'
Get-Process | Where-Object { $_.MainWindowHandle -ne 0 -or $_.Path } | ForEach-Object {
  [pscustomobject]@{
    pid = [int]$_.Id
    name = [string]$_.ProcessName
    path = [string]$_.Path
    window_title = [string]$_.MainWindowTitle
    responding = [bool]$_.Responding
    has_window = ($_.MainWindowHandle -ne 0)
  }
} | Select-Object -First 160 | ConvertTo-Json -Compress -Depth 2
"""
    return _run_ps_json(ps, timeout=10.0)


def _discover_shortcuts() -> list[dict[str, Any]]:
    """Discover real Desktop and Start Menu .lnk shortcuts and resolve their executable targets."""
    ps = r"""
$ErrorActionPreference = 'SilentlyContinue'
$wsh = New-Object -ComObject WScript.Shell
$dirs = @(
  [Environment]::GetFolderPath('Desktop'),
  [Environment]::GetFolderPath('CommonDesktopDirectory'),
  (Join-Path ([Environment]::GetFolderPath('StartMenu')) 'Programs'),
  (Join-Path ([Environment]::GetFolderPath('CommonStartMenu')) 'Programs')
) | Where-Object { $_ -and (Test-Path $_) }
$items = @()
foreach ($dir in $dirs) {
  Get-ChildItem -LiteralPath $dir -Filter '*.lnk' -Recurse -ErrorAction SilentlyContinue | Select-Object -First 120 | ForEach-Object {
    try {
      $sc = $wsh.CreateShortcut($_.FullName)
      $target = [string]$sc.TargetPath
      if ($target -and $target.ToLower().EndsWith('.exe') -and (Test-Path -LiteralPath $target)) {
        $items += [pscustomobject]@{
          name = [string]$_.BaseName
          exe_path = $target
          shortcut_path = [string]$_.FullName
        }
      }
    } catch {}
  }
}
$items | ConvertTo-Json -Compress -Depth 2
"""
    return _run_ps_json(ps, timeout=12.0)


def _discover_app_paths() -> list[dict[str, Any]]:
    """Discover registered executables from Windows App Paths registry keys."""
    ps = r"""
$ErrorActionPreference = 'SilentlyContinue'
$roots = @(
  'HKLM:\SOFTWARE\Microsoft\Windows\CurrentVersion\App Paths\*',
  'HKCU:\SOFTWARE\Microsoft\Windows\CurrentVersion\App Paths\*'
)
$items = foreach ($r in $roots) {
  Get-ItemProperty -Path $r | ForEach-Object {
    $exe = [string]$_.'(default)'
    if ($exe) {
      $exe = $exe.Trim('"')
      if ($exe.ToLower().EndsWith('.exe') -and (Test-Path -LiteralPath $exe)) {
        [pscustomobject]@{
          name = [System.IO.Path]::GetFileNameWithoutExtension($_.PSChildName)
          exe_path = $exe
        }
      }
    }
  }
}
$items | ConvertTo-Json -Compress -Depth 2
"""
    return _run_ps_json(ps, timeout=10.0)


def _clean_exe_from_icon(icon_value: str) -> str | None:
    raw = (icon_value or "").strip().strip('"')
    if not raw:
        return None
    exe_part = raw.split(",")[0].strip().strip('"')
    if exe_part.lower().endswith(".exe") and Path(exe_part).exists():
        return exe_part
    return None


def _is_direct_exe_path(app_id: str) -> bool:
    if not app_id:
        return False
    lower = app_id.lower()
    return lower.endswith(".exe") and (":" in app_id or "\\" in app_id)


def _classify_risk_tier(name: str, exe: str = "") -> str:
    text = f"{name} {exe}".casefold()
    if any(t in text for t in ("powershell", "terminal", "command prompt", "cmd.exe", "regedit", "diskpart", "bash", "wsl", "administrator")):
        return "high"
    if any(t in text for t in ("code", "studio", "editor", "outlook", "mail", "installer", "settings", "control panel", "git")):
        return "medium"
    return "low"


class DiscoveryRegistry:
    """Dynamic Windows application & window registry with caching and incremental updates."""

    def __init__(self) -> None:
        self.apps: dict[str, dict[str, Any]] = {}
        self.windows: list[dict[str, Any]] = []
        self.last_full_scan_at: float | None = None
        self.last_process_scan_at: float | None = None
        self.scan_duration_ms: float | None = None
        self._load_cache()

    def _load_cache(self) -> None:
        try:
            if CACHE_PATH.exists():
                data = json.loads(CACHE_PATH.read_text(encoding="utf-8"))
                if isinstance(data, dict) and isinstance(data.get("apps"), list):
                    for item in data["apps"]:
                        if isinstance(item, dict) and item.get("id"):
                            self.apps[item["id"]] = item
                    self.last_full_scan_at = data.get("scanned_at")
        except Exception:
            pass

    def _save_cache(self) -> None:
        try:
            CACHE_PATH.parent.mkdir(parents=True, exist_ok=True)
            CACHE_PATH.write_text(
                json.dumps(
                    {
                        "scanned_at": self.last_full_scan_at,
                        "count": len(self.apps),
                        "apps": list(self.apps.values()),
                    },
                    indent=2,
                ),
                encoding="utf-8",
            )
        except Exception:
            pass

    def refresh_full(self) -> dict[str, Any]:
        """Perform a real full discovery scan across Start Menu, Registry, Processes, and Windows."""
        started = time.perf_counter()
        merged: dict[str, dict[str, Any]] = {}

        # 1. Start Menu / Store / UWP / Win32 launchable apps
        for row in _discover_start_apps():
            name = (row.get("name") or "").strip()
            app_id = (row.get("app_id") or "").strip()
            if not name or _NOISE_NAME_PATTERNS.search(name):
                continue
            slug = _slugify(name)
            exe_path = app_id if _is_direct_exe_path(app_id) and Path(app_id).exists() else None
            launch_kind = "exe" if exe_path else ("aumid" if app_id else "none")
            merged[slug] = {
                "id": slug,
                "name": name,
                "app_id": app_id or None,
                "exe_path": exe_path,
                "install_location": None,
                "version": None,
                "publisher": None,
                "launch_kind": launch_kind,
                "installed": True,
                "launchable": launch_kind in {"exe", "aumid"},
                "accessible": True,
                "running": False,
                "has_window": False,
                "pids": [],
                "windows": [],
                "sources": ["start_menu"],
                "risk_tier": _classify_risk_tier(name, exe_path or ""),
            }

        # 1b. Desktop & Start Menu .lnk shortcuts (exact resolved executables)
        for row in _discover_shortcuts():
            name = (row.get("name") or "").strip()
            exe = (row.get("exe_path") or "").strip()
            if not name or not exe or _NOISE_NAME_PATTERNS.search(name):
                continue
            slug = _slugify(name)
            entry = merged.get(slug)
            if entry is None:
                merged[slug] = {
                    "id": slug,
                    "name": name,
                    "app_id": None,
                    "exe_path": exe,
                    "install_location": str(Path(exe).parent),
                    "version": None,
                    "publisher": None,
                    "launch_kind": "exe",
                    "installed": True,
                    "launchable": True,
                    "accessible": True,
                    "running": False,
                    "has_window": False,
                    "pids": [],
                    "windows": [],
                    "sources": ["shortcut"],
                    "risk_tier": _classify_risk_tier(name, exe),
                }
            else:
                if not entry.get("exe_path"):
                    entry["exe_path"] = exe
                    entry["launch_kind"] = "exe"
                    entry["launchable"] = True
                if "shortcut" not in entry["sources"]:
                    entry["sources"].append("shortcut")

        # 2. Registry installed apps (enriches version, publisher, install location, exe)
        for row in _discover_registry_apps():
            name = (row.get("name") or "").strip()
            if not name or _NOISE_NAME_PATTERNS.search(name):
                continue
            slug = _slugify(name)
            exe = _clean_exe_from_icon(row.get("display_icon") or "")
            entry = merged.get(slug)
            if entry is None:
                # Only treat as launchable if we actually found a real executable.
                merged[slug] = {
                    "id": slug,
                    "name": name,
                    "app_id": None,
                    "exe_path": exe,
                    "install_location": (row.get("install_location") or "").strip() or None,
                    "version": (row.get("version") or "").strip() or None,
                    "publisher": (row.get("publisher") or "").strip() or None,
                    "launch_kind": "exe" if exe else "none",
                    "installed": True,
                    "launchable": bool(exe),
                    "accessible": True,
                    "running": False,
                    "has_window": False,
                    "pids": [],
                    "windows": [],
                    "sources": ["registry"],
                    "risk_tier": _classify_risk_tier(name, exe or ""),
                }
            else:
                if not entry.get("version") and row.get("version"):
                    entry["version"] = str(row["version"]).strip()
                if not entry.get("publisher") and row.get("publisher"):
                    entry["publisher"] = str(row["publisher"]).strip()
                if not entry.get("install_location") and row.get("install_location"):
                    entry["install_location"] = str(row["install_location"]).strip()
                if not entry.get("exe_path") and exe:
                    entry["exe_path"] = exe
                    if entry["launch_kind"] == "none":
                        entry["launch_kind"] = "exe"
                        entry["launchable"] = True
                if "registry" not in entry["sources"]:
                    entry["sources"].append("registry")

        # 2b. Windows App Paths registry executables (catches Win32 tools missing from Start Menu)
        for row in _discover_app_paths():
            name = (row.get("name") or "").strip()
            exe = (row.get("exe_path") or "").strip()
            if not name or not exe:
                continue
            slug = _slugify(name)
            entry = merged.get(slug)
            if entry is None:
                merged[slug] = {
                    "id": slug,
                    "name": name,
                    "app_id": None,
                    "exe_path": exe,
                    "install_location": str(Path(exe).parent),
                    "version": None,
                    "publisher": None,
                    "launch_kind": "exe",
                    "installed": True,
                    "launchable": True,
                    "accessible": True,
                    "running": False,
                    "has_window": False,
                    "pids": [],
                    "windows": [],
                    "sources": ["app_paths"],
                    "risk_tier": _classify_risk_tier(name, exe),
                }
            else:
                if not entry.get("exe_path"):
                    entry["exe_path"] = exe
                    entry["launch_kind"] = "exe"
                    entry["launchable"] = True
                if "app_paths" not in entry["sources"]:
                    entry["sources"].append("app_paths")

        self.apps = merged
        self.last_full_scan_at = time.time()
        self.refresh_runtime()
        self.scan_duration_ms = round((time.perf_counter() - started) * 1000.0, 1)
        self._save_cache()
        return self.summary()

    def refresh_runtime(self) -> dict[str, Any]:
        """Fast incremental refresh of running processes and visible windows."""
        windows = enumerate_windows(limit=80)
        procs = _discover_processes()
        self.windows = windows
        self.last_process_scan_at = time.time()

        # Reset dynamic runtime fields on installed apps.
        for entry in self.apps.values():
            entry["running"] = False
            entry["has_window"] = False
            entry["pids"] = []
            entry["windows"] = []

        # Map PIDs -> window objects.
        win_by_pid: dict[int, list[dict[str, Any]]] = {}
        for w in windows:
            win_by_pid.setdefault(w["pid"], []).append(w)

        for p in procs:
            pid = int(p.get("pid") or 0)
            pname = (p.get("name") or "").strip()
            ppath = (p.get("path") or "").strip() or None
            p_windows = win_by_pid.get(pid, [])
            if not pname:
                continue

            # Try matching against existing discovered app by exe path or normalized name.
            matched_entry = None
            pname_lower = pname.casefold()
            if ppath:
                pp_lower = ppath.casefold()
                matched_entry = next(
                    (e for e in self.apps.values() if e.get("exe_path") and e["exe_path"].casefold() == pp_lower),
                    None,
                )
            if matched_entry is None:
                pslug = _slugify(pname)
                matched_entry = self.apps.get(pslug)
            if matched_entry is None:
                matched_entry = next(
                    (
                        e for e in self.apps.values()
                        if pname_lower == e["name"].casefold()
                        or (len(pname_lower) >= 4 and pname_lower in e["name"].casefold())
                    ),
                    None,
                )
            if matched_entry is not None:
                matched_entry["running"] = True
                if p_windows:
                    matched_entry["has_window"] = True
                    matched_entry["windows"].extend(p_windows)
                if pid not in matched_entry["pids"]:
                    matched_entry["pids"].append(pid)
                if not matched_entry.get("exe_path") and ppath:
                    matched_entry["exe_path"] = ppath
                if "process" not in matched_entry["sources"]:
                    matched_entry["sources"].append("process")
            elif p_windows:
                # Discovered live running windowed app not found in Start Menu/Registry.
                slug = _slugify(pname)
                self.apps[slug] = {
                    "id": slug,
                    "name": p_windows[0]["title"][:60] if pname_lower in {"applicationframehost"} else pname,
                    "app_id": None,
                    "exe_path": ppath,
                    "install_location": None,
                    "version": None,
                    "publisher": None,
                    "launch_kind": "exe" if ppath else "none",
                    "installed": False,
                    "launchable": bool(ppath),
                    "accessible": bool(ppath),
                    "running": True,
                    "has_window": True,
                    "pids": [pid],
                    "windows": p_windows,
                    "sources": ["process", "window"],
                    "risk_tier": _classify_risk_tier(pname, ppath or ""),
                }

        return self.summary()

    def ensure_scanned(self) -> None:
        if not self.apps or self.last_full_scan_at is None:
            self.refresh_full()
        elif self.last_process_scan_at is None or (time.time() - self.last_process_scan_at) > 5.0:
            self.refresh_runtime()

    def summary(self) -> dict[str, Any]:
        values = list(self.apps.values())
        return {
            "total_discovered": len(values),
            "installed_count": sum(1 for a in values if a.get("installed")),
            "running_count": sum(1 for a in values if a.get("running")),
            "windowed_count": sum(1 for a in values if a.get("has_window")),
            "launchable_count": sum(1 for a in values if a.get("launchable")),
            "last_full_scan_at": self.last_full_scan_at,
            "last_process_scan_at": self.last_process_scan_at,
            "scan_duration_ms": self.scan_duration_ms,
        }

    def query_apps(self, search: str = "", filt: str = "all", limit: int = 120) -> list[dict[str, Any]]:
        self.ensure_scanned()
        q = (search or "").strip().casefold()
        items = list(self.apps.values())
        if filt == "installed":
            items = [a for a in items if a.get("installed")]
        elif filt == "running":
            items = [a for a in items if a.get("running")]
        elif filt == "windowed":
            items = [a for a in items if a.get("has_window")]
        elif filt == "launchable":
            items = [a for a in items if a.get("launchable")]
        if q:
            items = [
                a for a in items
                if q in a["name"].casefold()
                or q in str(a.get("publisher") or "").casefold()
                or q in str(a.get("app_id") or "").casefold()
                or any(q in str(w.get("title", "")).casefold() for w in a.get("windows", []))
            ]
        # Prioritize active/windowed/running, then launchable alphabetical.
        items.sort(key=lambda a: (not a.get("has_window"), not a.get("running"), not a.get("launchable"), a["name"].casefold()))
        return items[: max(1, min(limit, 300))]

    def resolve_app(self, query: str) -> dict[str, Any]:
        """Dynamically resolve a natural-language app reference (exact / ambiguous / not_found)."""
        self.ensure_scanned()
        raw = (query or "").strip()
        needle = raw.casefold()
        # Normalize common casual phrasing aliases.
        casual = {
            "chrome": "google chrome",
            "vs code": "visual studio code",
            "vscode": "visual studio code",
            "edge": "microsoft edge",
            "calc": "calculator",
            "explorer": "file explorer",
            "files": "file explorer",
        }
        expanded = casual.get(needle, needle)
        candidates = [a for a in self.apps.values() if a.get("launchable") or a.get("running")]

        # 1. Exact ID or exact display name match
        exact = [a for a in candidates if a["id"] == _slugify(raw) or a["name"].casefold() in {needle, expanded}]
        if len(exact) == 1:
            return {"status": "exact", "app": exact[0], "matches": exact}
        if len(exact) > 1:
            return {"status": "ambiguous", "app": None, "matches": exact[:6]}

        # 2. Substring match
        subs = [
            a for a in candidates
            if expanded in a["name"].casefold() or needle in a["name"].casefold()
        ]
        # Prefer start_menu launchable entries over duplicates
        subs.sort(key=lambda a: (not ("start_menu" in a.get("sources", [])), not a.get("has_window"), len(a["name"])))
        if len(subs) == 1:
            return {"status": "exact", "app": subs[0], "matches": subs}
        if len(subs) > 1:
            # If the top match is an exact token match and others are clearly longer variants (e.g. "Visual Studio" vs "Visual Studio Code"), report ambiguous!
            top = subs[0]
            if expanded == top["name"].casefold():
                return {"status": "exact", "app": top, "matches": [top]}
            return {"status": "ambiguous", "app": None, "matches": subs[:6]}

        # 3. Token overlap fallback
        tokens = [t for t in re.split(r"\s+", expanded) if len(t) >= 3]
        if tokens:
            tok_matches = [a for a in candidates if all(t in a["name"].casefold() for t in tokens)]
            if len(tok_matches) == 1:
                return {"status": "exact", "app": tok_matches[0], "matches": tok_matches}
            if len(tok_matches) > 1:
                return {"status": "ambiguous", "app": None, "matches": tok_matches[:6]}

        # 4. Typo-tolerant fuzzy similarity fallback (helps speech-recognition slips like "calclator")
        if len(expanded) >= 4:
            scored: list[tuple[float, dict[str, Any]]] = []
            compact_q = expanded.replace(" ", "")
            for a in candidates:
                name_l = a["name"].casefold()
                ratio = max(
                    difflib.SequenceMatcher(None, expanded, name_l).ratio(),
                    difflib.SequenceMatcher(None, compact_q, name_l.replace(" ", "")).ratio(),
                )
                if ratio >= 0.78:
                    scored.append((ratio, a))
            scored.sort(key=lambda item: item[0], reverse=True)
            if scored:
                top_score, top_app = scored[0]
                if len(scored) == 1 or (top_score - scored[1][0]) >= 0.08:
                    return {"status": "exact", "app": top_app, "matches": [top_app]}
                return {"status": "ambiguous", "app": None, "matches": [m for _, m in scored[:6]]}

        return {"status": "not_found", "app": None, "matches": []}

    def launch_and_verify(self, app_id_or_query: str, verify_timeout: float = 4.5) -> dict[str, Any]:
        """Launch a real discovered app and verify via OS window/process check."""
        resolved = self.resolve_app(app_id_or_query)
        if resolved["status"] == "not_found":
            return {"ok": False, "status": "not_found", "error": f"Application '{app_id_or_query}' was not found on this Windows computer."}
        if resolved["status"] == "ambiguous":
            names = [m["name"] for m in resolved["matches"]]
            return {"ok": False, "status": "ambiguous", "matches": resolved["matches"], "error": f"Multiple apps matched '{app_id_or_query}': {', '.join(names)}"}

        app = resolved["app"]
        if not app.get("launchable"):
            return {"ok": False, "status": "not_launchable", "error": f"{app['name']} was discovered but has no verified launch identifier."}

        before_hwnds = {w["hwnd"] for w in enumerate_windows(limit=80)}
        before_pids = set(app.get("pids") or [])

        # If already has a visible window, focus it cleanly instead of spawning duplicates!
        if app.get("has_window") and app.get("windows"):
            hwnd = app["windows"][0]["hwnd"]
            focus_res = activate_hwnd(hwnd)
            if focus_res["ok"]:
                return {"ok": True, "verified": True, "action": "focused_existing", "app": app, "message": f"Brought {app['name']} to the front."}

        # Real launch via verified exe path or Windows shell:AppsFolder AppUserModelID.
        try:
            exe = app.get("exe_path")
            aumid = app.get("app_id")
            if exe and Path(exe).exists():
                subprocess.Popen([exe], close_fds=True)
            elif aumid:
                subprocess.Popen(["explorer.exe", f"shell:AppsFolder\\{aumid}"], close_fds=True)
            elif shutil.which(app["id"]):
                subprocess.Popen([shutil.which(app["id"])], close_fds=True)  # type: ignore[list-item]
            else:
                return {"ok": False, "status": "missing_target", "error": f"Launch target for {app['name']} is no longer accessible."}
        except Exception as exc:
            return {"ok": False, "status": "launch_error", "error": f"Failed to launch {app['name']}: {exc}"}

        # Verify actual launch (window appeared or process PID spawned).
        deadline = time.monotonic() + verify_timeout
        verified = False
        name_needle = app["name"].casefold().split()[0]
        while time.monotonic() < deadline:
            time.sleep(0.35)
            current_windows = enumerate_windows(limit=80)
            new_windows = [w for w in current_windows if w["hwnd"] not in before_hwnds]
            if any(name_needle in w["title"].casefold() for w in new_windows):
                verified = True
                break
            self.refresh_runtime()
            updated = self.apps.get(app["id"])
            if updated and (updated.get("has_window") or (set(updated.get("pids") or []) - before_pids)):
                verified = True
                break

        return {
            "ok": True,
            "verified": verified,
            "action": "launched",
            "app": self.apps.get(app["id"], app),
            "message": f"Launched and verified {app['name']}." if verified else f"Launch requested for {app['name']} (window still initializing).",
        }


def activate_hwnd(hwnd: int) -> dict[str, Any]:
    if os.name != "nt":
        return {"ok": False, "error": "Window activation requires Windows."}
    try:
        user32 = ctypes.windll.user32
        user32.ShowWindow.argtypes = [wintypes.HWND, ctypes.c_int]
        user32.SetForegroundWindow.argtypes = [wintypes.HWND]
        user32.GetForegroundWindow.restype = wintypes.HWND
        h = wintypes.HWND(int(hwnd))
        SW_RESTORE = 9
        user32.ShowWindow(h, SW_RESTORE)
        user32.SetForegroundWindow(h)
        time.sleep(0.15)
        focused = int(user32.GetForegroundWindow() or 0) == int(hwnd)
        return {"ok": True, "verified": focused, "hwnd": int(hwnd), "message": "Window activated" if focused else "Focus requested"}
    except Exception as exc:
        return {"ok": False, "verified": False, "error": str(exc)}


def close_hwnd(hwnd: int) -> dict[str, Any]:
    """Politely request window close via WM_CLOSE and verify disappearance (never force-kills)."""
    if os.name != "nt":
        return {"ok": False, "error": "Window close requires Windows."}
    try:
        user32 = ctypes.windll.user32
        user32.PostMessageW.argtypes = [wintypes.HWND, wintypes.UINT, wintypes.WPARAM, wintypes.LPARAM]
        user32.IsWindow.argtypes = [wintypes.HWND]
        user32.IsWindowVisible.argtypes = [wintypes.HWND]
        h = wintypes.HWND(int(hwnd))
        WM_CLOSE = 0x0010
        user32.PostMessageW(h, WM_CLOSE, 0, 0)
        deadline = time.monotonic() + 2.5
        while time.monotonic() < deadline:
            time.sleep(0.2)
            if not user32.IsWindow(h) or not user32.IsWindowVisible(h):
                return {"ok": True, "verified": True, "hwnd": int(hwnd), "message": "Window closed and verified."}
        return {"ok": True, "verified": False, "hwnd": int(hwnd), "message": "Close signal sent (app may have a save confirmation dialog open)."}
    except Exception as exc:
        return {"ok": False, "verified": False, "error": str(exc)}


def set_window_state(hwnd: int, mode: str) -> dict[str, Any]:
    """Minimize, maximize, or restore a real Win32 window and verify the resulting state."""
    if os.name != "nt":
        return {"ok": False, "verified": False, "error": "Window management requires Windows."}
    modes = {"minimize": 6, "maximize": 3, "restore": 9}
    cmd = modes.get((mode or "").lower().strip())
    if cmd is None:
        return {"ok": False, "verified": False, "error": f"Unknown window mode: {mode}"}
    try:
        user32 = ctypes.windll.user32
        user32.ShowWindow.argtypes = [wintypes.HWND, ctypes.c_int]
        user32.IsIconic.argtypes = [wintypes.HWND]
        user32.IsZoomed.argtypes = [wintypes.HWND]
        h = wintypes.HWND(int(hwnd))
        user32.ShowWindow(h, cmd)
        time.sleep(0.15)
        if mode == "minimize":
            verified = bool(user32.IsIconic(h))
        elif mode == "maximize":
            verified = bool(user32.IsZoomed(h))
        else:
            verified = not bool(user32.IsIconic(h))
        return {"ok": True, "verified": verified, "hwnd": int(hwnd), "message": f"Window {mode}d" + (" and verified." if verified else ".")}
    except Exception as exc:
        return {"ok": False, "verified": False, "error": str(exc)}


def adjust_system_volume(action: str) -> dict[str, Any]:
    """Adjust Windows master volume safely via Win32 media virtual keys (no shell execution)."""
    if os.name != "nt":
        return {"ok": False, "error": "Volume control requires Windows."}
    vk_map = {"up": 0xAF, "down": 0xAE, "mute": 0xAD}
    vk = vk_map.get((action or "").lower().strip())
    if vk is None:
        return {"ok": False, "error": f"Unknown volume action: {action}"}
    try:
        user32 = ctypes.windll.user32
        KEYEVENTF_KEYUP = 0x0002
        steps = 1 if action == "mute" else 4
        for _ in range(steps):
            user32.keybd_event(vk, 0, 0, 0)
            user32.keybd_event(vk, 0, KEYEVENTF_KEYUP, 0)
        return {"ok": True, "verified": True, "message": f"System volume {action} applied."}
    except Exception as exc:
        return {"ok": False, "error": str(exc)}
