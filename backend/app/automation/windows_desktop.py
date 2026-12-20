"""Real Windows desktop automation, window detection, UI Automation, and app registry."""
from __future__ import annotations

import ctypes
from ctypes import wintypes
import importlib.util
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import time
from typing import Any
from urllib.parse import urlparse
import webbrowser

import httpx2
from app.config import settings

# Known common Windows application aliases and launch specs.
APP_LAUNCHERS: dict[str, dict[str, Any]] = {
    "chrome": {
        "display_name": "Google Chrome",
        "executables": [
            "chrome",
            r"C:\Program Files\Google\Chrome\Application\chrome.exe",
            r"C:\Program Files (x86)\Google\Chrome\Application\chrome.exe",
        ],
        "match": ("chrome", "google chrome"),
        "default_risk": "low",
        "supports_uia": True,
    },
    "edge": {
        "display_name": "Microsoft Edge",
        "executables": [
            "msedge",
            r"C:\Program Files (x86)\Microsoft\Edge\Application\msedge.exe",
            r"C:\Program Files\Microsoft\Edge\Application\msedge.exe",
        ],
        "match": ("msedge", "microsoft edge", "edge"),
        "default_risk": "low",
        "supports_uia": True,
    },
    "brave": {
        "display_name": "Brave Browser",
        "executables": [
            "brave",
            r"C:\Program Files\BraveSoftware\Brave-Browser\Application\brave.exe",
        ],
        "match": ("brave",),
        "default_risk": "low",
        "supports_uia": True,
    },
    "vscode": {
        "display_name": "Visual Studio Code",
        "executables": [
            "code",
            str(Path.home() / r"AppData\Local\Programs\Microsoft VS Code\Code.exe"),
        ],
        "match": ("visual studio code", "vscode", "code.exe"),
        "default_risk": "medium",
        "supports_uia": True,
    },
    "explorer": {
        "display_name": "File Explorer",
        "executables": ["explorer.exe"],
        "match": ("file explorer", "explorer"),
        "default_risk": "low",
        "supports_uia": True,
    },
    "notepad": {
        "display_name": "Notepad",
        "executables": ["notepad.exe"],
        "match": ("notepad",),
        "default_risk": "low",
        "supports_uia": True,
    },
    "calculator": {
        "display_name": "Calculator",
        "executables": ["calc.exe"],
        "match": ("calculator", "calc"),
        "default_risk": "low",
        "supports_uia": True,
    },
    "terminal": {
        "display_name": "Windows Terminal",
        "executables": ["wt.exe", "powershell.exe"],
        "match": ("terminal", "powershell", "cmd.exe"),
        "default_risk": "high",
        "supports_uia": True,
    },
    "settings": {
        "display_name": "Windows Settings",
        "uri": "ms-settings:",
        "executables": [],
        "match": ("settings",),
        "default_risk": "medium",
        "supports_uia": True,
    },
}

_APP_NAME_ALIASES = {
    "google chrome": "chrome",
    "browser": "chrome",
    "microsoft edge": "edge",
    "msedge": "edge",
    "vs code": "vscode",
    "visual studio code": "vscode",
    "code": "vscode",
    "file explorer": "explorer",
    "files": "explorer",
    "calc": "calculator",
    "windows terminal": "terminal",
    "powershell": "terminal",
    "windows settings": "settings",
}

PERMISSIONS_PATH = Path(settings.data_dir) / "app_permissions.json"


def _classify_app(title: str) -> tuple[str, str]:
    lower = (title or "").casefold()
    for app_id, spec in APP_LAUNCHERS.items():
        if any(token in lower for token in spec["match"]):
            return app_id, spec["display_name"]
    if "antigravity" in lower:
        return "antigravity", "Antigravity IDE"
    if " - " in title:
        tail = title.split(" - ")[-1].strip()
        slug = re.sub(r"[^a-z0-9]+", "_", tail.casefold()).strip("_") or "window"
        return slug[:40], tail[:60]
    return "desktop", title[:60] or "Desktop"


def _get_window_text(user32: Any, hwnd: int) -> str:
    length = user32.GetWindowTextLengthW(hwnd)
    if length <= 0:
        return ""
    buf = ctypes.create_unicode_buffer(length + 1)
    user32.GetWindowTextW(hwnd, buf, length + 1)
    return buf.value.strip()


def get_active_window_info() -> dict[str, Any] | None:
    """Return active foreground window metadata using Win32 ctypes (safe on headless/restricted desks)."""
    if os.name != "nt":
        return None
    try:
        user32 = ctypes.windll.user32
        hwnd = user32.GetForegroundWindow()
        if not hwnd:
            return None
        title = _get_window_text(user32, hwnd)
        if not title:
            return None
        rect = wintypes.RECT()
        bounds = None
        if user32.GetWindowRect(hwnd, ctypes.byref(rect)):
            bounds = {
                "left": rect.left,
                "top": rect.top,
                "width": max(0, rect.right - rect.left),
                "height": max(0, rect.bottom - rect.top),
            }
        pid = wintypes.DWORD(0)
        user32.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
        app_id, app_name = _classify_app(title)
        return {
            "hwnd": int(hwnd),
            "pid": int(pid.value),
            "title": title[:160],
            "app_id": app_id,
            "app_name": app_name,
            "bounds": bounds,
            "updated_at": time.time(),
        }
    except Exception:
        return None


def list_open_windows(limit: int = 30) -> list[dict[str, Any]]:
    """Enumerate visible top-level Windows desktop windows."""
    if os.name != "nt":
        return []
    results: list[dict[str, Any]] = []
    seen_titles: set[str] = set()
    try:
        user32 = ctypes.windll.user32
        active_hwnd = user32.GetForegroundWindow()

        enum_proc = ctypes.WINFUNCTYPE(ctypes.c_bool, wintypes.HWND, wintypes.LPARAM)

        def callback(hwnd: int, _lparam: int) -> bool:
            if len(results) >= limit:
                return False
            if not user32.IsWindowVisible(hwnd):
                return True
            title = _get_window_text(user32, hwnd)
            if not title or title in seen_titles or title in {"Program Manager"}:
                return True
            seen_titles.add(title)
            app_id, app_name = _classify_app(title)
            pid = wintypes.DWORD(0)
            user32.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
            results.append({
                "hwnd": int(hwnd),
                "pid": int(pid.value),
                "title": title[:160],
                "app_id": app_id,
                "app_name": app_name,
                "is_active": int(hwnd) == int(active_hwnd),
            })
            return True

        user32.EnumWindows(enum_proc(callback), 0)
    except Exception:
        pass
    return results


def automation_capabilities() -> dict[str, Any]:
    """Honestly report which desktop/browser automation layers are available."""
    has_playwright = importlib.util.find_spec("playwright") is not None
    has_pywinauto = importlib.util.find_spec("pywinauto") is not None
    has_pyautogui = importlib.util.find_spec("pyautogui") is not None
    has_uia_dotnet = os.name == "nt" and shutil.which("powershell") is not None
    return {
        "windows_uia": has_uia_dotnet,
        "windows_uia_backend": "System.Windows.Automation (.NET UIA)" if has_uia_dotnet else None,
        "win32_window_api": os.name == "nt",
        "pywinauto_installed": has_pywinauto,
        "playwright_installed": has_playwright,
        "pyautogui_fallback": has_pyautogui,
        "browser_automation_status": (
            "Playwright installed" if has_playwright else "Not installed (uses Windows UIA / URL launch / PyAutoGUI fallback)"
        ),
    }


def load_app_permissions() -> dict[str, dict[str, Any]]:
    defaults: dict[str, dict[str, Any]] = {}
    for app_id, spec in APP_LAUNCHERS.items():
        defaults[app_id] = {
            "app_id": app_id,
            "display_name": spec["display_name"],
            "allowed": app_id != "terminal",  # terminal requires explicit opt-in
            "risk_tier": spec["default_risk"],
            "supports_uia": spec["supports_uia"],
        }
    try:
        if PERMISSIONS_PATH.exists():
            saved = json.loads(PERMISSIONS_PATH.read_text(encoding="utf-8"))
            if isinstance(saved, dict):
                for app_id, policy in saved.items():
                    if isinstance(policy, dict):
                        defaults[app_id] = {
                            "app_id": app_id,
                            "display_name": str(policy.get("display_name", app_id)),
                            "allowed": bool(policy.get("allowed", False)),
                            "risk_tier": str(policy.get("risk_tier", "medium")),
                            "supports_uia": bool(policy.get("supports_uia", True)),
                        }
    except Exception:
        pass
    return defaults


def save_app_permission(app_id: str, allowed: bool, risk_tier: str | None = None, display_name: str | None = None) -> dict[str, Any]:
    permissions = load_app_permissions()
    existing = permissions.get(app_id, {
        "app_id": app_id,
        "display_name": display_name or app_id,
        "allowed": False,
        "risk_tier": risk_tier or "medium",
        "supports_uia": True,
    })
    existing["allowed"] = bool(allowed)
    if risk_tier in {"low", "medium", "high"}:
        existing["risk_tier"] = risk_tier
    if display_name:
        existing["display_name"] = display_name[:80]
    permissions[app_id] = existing
    PERMISSIONS_PATH.parent.mkdir(parents=True, exist_ok=True)
    PERMISSIONS_PATH.write_text(json.dumps(permissions, indent=2), encoding="utf-8")
    return existing


def is_app_allowed(app_id: str) -> bool:
    permissions = load_app_permissions()
    policy = permissions.get(app_id)
    if policy is None:
        return True
    return bool(policy.get("allowed", True))


def open_app(app_query: str) -> dict[str, Any]:
    """Launch a real Windows application (respecting app permissions)."""
    raw = (app_query or "").strip().casefold()
    app_id = _APP_NAME_ALIASES.get(raw, raw)
    spec = APP_LAUNCHERS.get(app_id)
    if spec is None:
        return {"ok": False, "error": f"Unsupported application '{app_query}'. Allowed presets: {', '.join(sorted(APP_LAUNCHERS))}."}
    if not is_app_allowed(app_id):
        return {"ok": False, "error": f"{spec['display_name']} is blocked by Application permissions."}

    if spec.get("uri"):
        os.startfile(spec["uri"])  # type: ignore[attr-defined]
        return {"ok": True, "app_id": app_id, "message": f"Opened {spec['display_name']}"}

    for candidate in spec["executables"]:
        resolved = shutil.which(candidate) if not Path(candidate).is_absolute() else (candidate if Path(candidate).exists() else None)
        if resolved:
            subprocess.Popen([resolved], close_fds=True)
            return {"ok": True, "app_id": app_id, "executable": resolved, "message": f"Launched {spec['display_name']}"}
    return {"ok": False, "error": f"Could not locate executable for {spec['display_name']} on this system."}


def focus_window(title_query: str) -> dict[str, Any]:
    """Bring an open window matching title_query to the foreground."""
    needle = (title_query or "").strip().casefold()
    if not needle:
        return {"ok": False, "error": "Window title query is empty."}
    windows = list_open_windows(limit=60)
    match = next((w for w in windows if needle in w["title"].casefold() or needle in w["app_name"].casefold()), None)
    if not match:
        return {"ok": False, "error": f"No visible window matched '{title_query}'."}
    try:
        user32 = ctypes.windll.user32
        hwnd = match["hwnd"]
        SW_RESTORE = 9
        user32.ShowWindow(hwnd, SW_RESTORE)
        user32.SetForegroundWindow(hwnd)
        return {"ok": True, "window": match, "message": f"Focused {match['title']}"}
    except Exception as exc:
        return {"ok": False, "error": f"Failed to focus window: {exc}"}


def open_url(url: str) -> dict[str, Any]:
    """Open a safe http/https URL in the user's browser."""
    cleaned = (url or "").strip()
    if not cleaned:
        return {"ok": False, "error": "URL is empty."}
    if not cleaned.startswith(("http://", "https://")):
        cleaned = f"https://{cleaned}"
    parsed = urlparse(cleaned)
    if parsed.scheme not in {"http", "https"} or not parsed.netloc:
        return {"ok": False, "error": f"Invalid or unsupported URL: {url}"}
    webbrowser.open(cleaned, new=2)
    return {"ok": True, "url": cleaned, "message": f"Opened {cleaned}"}


def find_files(query: str, limit: int = 8) -> dict[str, Any]:
    """Search common user folders (Documents, Downloads, Desktop) sorted by newest modified."""
    terms = [t for t in re.split(r"\s+", (query or "").casefold().strip()) if t and t not in {"my", "the", "latest", "recent", "find", "file"}]
    roots = [Path.home() / name for name in ("Documents", "Downloads", "Desktop") if (Path.home() / name).exists()]
    matches: list[tuple[float, dict[str, Any]]] = []
    max_scanned = 4000
    scanned = 0
    for root in roots:
        for path in root.rglob("*"):
            scanned += 1
            if scanned > max_scanned:
                break
            try:
                if not path.is_file():
                    continue
                name_lower = path.name.casefold()
                if terms and not all(term in name_lower for term in terms):
                    continue
                stat = path.stat()
                matches.append((
                    stat.st_mtime,
                    {
                        "name": path.name,
                        "path": str(path),
                        "folder": str(path.parent),
                        "size_bytes": stat.st_size,
                        "modified_at": stat.st_mtime,
                    },
                ))
            except OSError:
                continue
    matches.sort(key=lambda item: item[0], reverse=True)
    items = [entry for _, entry in matches[: max(1, min(limit, 20))]]
    return {
        "ok": True,
        "query": query,
        "count": len(items),
        "files": items,
        "message": f"Found {len(items)} matching file(s)" if items else f"No files matched '{query}' in Documents, Downloads, or Desktop.",
    }


def open_known_folder(folder_name: str) -> dict[str, Any]:
    """Open a standard user folder (Downloads, Documents, Desktop, Pictures) in File Explorer."""
    mapping = {
        "downloads": Path.home() / "Downloads",
        "documents": Path.home() / "Documents",
        "desktop": Path.home() / "Desktop",
        "pictures": Path.home() / "Pictures",
        "home": Path.home(),
    }
    target = mapping.get((folder_name or "").strip().casefold())
    if target is None or not target.exists():
        return {"ok": False, "error": f"Folder '{folder_name}' not found."}
    if os.name == "nt":
        os.startfile(str(target))  # type: ignore[attr-defined]
        return {"ok": True, "path": str(target), "message": f"Opened {target.name} folder"}
    return {"ok": False, "error": "Folder launch is only supported on Windows."}


def open_user_file(file_path: str) -> dict[str, Any]:
    """Safely open a file only if it resides inside the user's Documents, Downloads, or Desktop."""
    try:
        resolved = Path(file_path).expanduser().resolve()
    except Exception:
        return {"ok": False, "error": "Invalid file path."}
    allowed_roots = [
        (Path.home() / name).resolve()
        for name in ("Documents", "Downloads", "Desktop")
        if (Path.home() / name).exists()
    ]
    if not any(resolved.is_relative_to(root) for root in allowed_roots):
        return {"ok": False, "error": "Refused to open file outside Documents, Downloads, or Desktop."}
    if not resolved.exists() or not resolved.is_file():
        return {"ok": False, "error": f"File not found: {resolved.name}"}
    if os.name == "nt":
        os.startfile(str(resolved))  # type: ignore[attr-defined]
        return {"ok": True, "path": str(resolved), "message": f"Opened {resolved.name}"}
    return {"ok": False, "error": "Opening files is only supported on Windows."}


def inspect_active_ui_elements(max_elements: int = 40, timeout: float = 8.0) -> dict[str, Any]:
    """Inspect real Windows UI Automation elements in the active foreground window."""
    if os.name != "nt":
        return {"ok": False, "elements": [], "error": "Windows UI Automation is only available on Windows."}
    ps_script = r"""
$ErrorActionPreference = 'Stop'
Add-Type -AssemblyName UIAutomationClient
Add-Type -AssemblyName UIAutomationTypes
$root = [System.Windows.Automation.AutomationElement]::FocusedElement
$hwnd = [System.IntPtr]::Zero
try {
  Add-Type -MemberDefinition '[DllImport("user32.dll")] public static extern System.IntPtr GetForegroundWindow();' -Name Win32UIA -Namespace OTAI -PassThru | Out-Null
  $hwnd = [OTAI.Win32UIA]::GetForegroundWindow()
} catch {}
$win = $null
if ($hwnd -ne [System.IntPtr]::Zero) {
  try { $win = [System.Windows.Automation.AutomationElement]::FromHandle($hwnd) } catch {}
}
if (-not $win) { $win = $root }
if (-not $win) { Write-Output '[]'; exit 0 }
$winRect = $win.Current.BoundingRectangle
$cond = New-Object System.Windows.Automation.OrCondition(
  (New-Object System.Windows.Automation.PropertyCondition([System.Windows.Automation.AutomationElement]::ControlTypeProperty, [System.Windows.Automation.ControlType]::Button)),
  (New-Object System.Windows.Automation.PropertyCondition([System.Windows.Automation.AutomationElement]::ControlTypeProperty, [System.Windows.Automation.ControlType]::Edit)),
  (New-Object System.Windows.Automation.PropertyCondition([System.Windows.Automation.AutomationElement]::ControlTypeProperty, [System.Windows.Automation.ControlType]::Hyperlink)),
  (New-Object System.Windows.Automation.PropertyCondition([System.Windows.Automation.AutomationElement]::ControlTypeProperty, [System.Windows.Automation.ControlType]::TabItem)),
  (New-Object System.Windows.Automation.PropertyCondition([System.Windows.Automation.AutomationElement]::ControlTypeProperty, [System.Windows.Automation.ControlType]::MenuItem))
)
$found = $win.FindAll([System.Windows.Automation.TreeScope]::Descendants, $cond)
$items = @()
for ($i = 0; $i -lt $found.Count -and $items.Count -lt """ + str(int(max_elements)) + r"""; $i++) {
  $el = $found.Item($i)
  try {
    if ($el.Current.IsOffscreen) { continue }
    $name = [string]$el.Current.Name
    if ([string]::IsNullOrWhiteSpace($name)) { continue }
    $r = $el.Current.BoundingRectangle
    if ($r.Width -le 0 -or $r.Height -le 0) { continue }
    $items += [pscustomobject]@{
      name = $name.Substring(0, [Math]::Min(80, $name.Length))
      control_type = $el.Current.ControlType.ProgrammaticName -replace '^ControlType\.', ''
      automation_id = [string]$el.Current.AutomationId
      x = [int]($r.X + $r.Width / 2)
      y = [int]($r.Y + $r.Height / 2)
      width = [int]$r.Width
      height = [int]$r.Height
      window_title = [string]$win.Current.Name
    }
  } catch {}
}
$items | ConvertTo-Json -Compress -Depth 3
"""
    try:
        completed = subprocess.run(
            ["powershell", "-NoProfile", "-NonInteractive", "-Command", ps_script],
            capture_output=True,
            text=True,
            timeout=timeout,
        )
        if completed.returncode != 0:
            err = (completed.stderr or completed.stdout or "UIA inspection failed").strip()[:280]
            return {"ok": False, "elements": [], "error": err}
        raw = (completed.stdout or "").strip()
        if not raw:
            return {"ok": True, "elements": [], "count": 0}
        parsed = json.loads(raw)
        elements = parsed if isinstance(parsed, list) else [parsed]
        return {"ok": True, "elements": elements, "count": len(elements)}
    except subprocess.TimeoutExpired:
        return {"ok": False, "elements": [], "error": f"UI Automation inspection timed out after {timeout:.0f}s."}
    except Exception as exc:
        return {"ok": False, "elements": [], "error": str(exc)[:280]}


def click_ui_element(name: str, control_type: str = "") -> dict[str, Any]:
    """Locate a real Windows UI Automation control by name and click its center (no blind coords)."""
    needle = (name or "").strip().casefold()
    if not needle:
        return {"ok": False, "error": "Element name is empty."}
    inspection = inspect_active_ui_elements(max_elements=80, timeout=8.0)
    if not inspection["ok"]:
        return {"ok": False, "error": inspection.get("error") or "UI Automation lookup failed."}
    elements = inspection["elements"]
    ctype = (control_type or "").casefold()
    match = next(
        (
            el for el in elements
            if needle in str(el.get("name", "")).casefold()
            and (not ctype or ctype in str(el.get("control_type", "")).casefold())
        ),
        None,
    )
    if not match:
        return {"ok": False, "error": f"No visible UI Automation element matched '{name}'."}
    try:
        import pyautogui
        pyautogui.FAILSAFE = True
        pyautogui.click(int(match["x"]), int(match["y"]))
        return {"ok": True, "element": match, "message": f"Clicked {match['control_type']} '{match['name']}' via UI Automation."}
    except Exception as exc:
        return {"ok": False, "error": f"Failed clicking UI element: {exc}"}


async def fetch_url_text(url: str, max_chars: int = 3500, timeout: float = 12.0) -> dict[str, Any]:
    """Fetch public HTTP/HTTPS page text safely for summarization without browser scripting."""
    cleaned = (url or "").strip()
    if not cleaned.startswith(("http://", "https://")):
        cleaned = f"https://{cleaned}"
    parsed = urlparse(cleaned)
    if parsed.scheme not in {"http", "https"} or not parsed.netloc:
        return {"ok": False, "error": f"Invalid URL: {url}"}
    try:
        async with httpx2.AsyncClient(timeout=timeout, follow_redirects=True) as http:
            resp = await http.get(cleaned, headers={"User-Agent": "OperationTheaterAI/0.2"})
        if resp.status_code >= 400:
            return {"ok": False, "error": f"HTTP {resp.status_code} fetching {cleaned}"}
        raw_html = resp.text
        # Remove scripts/styles and HTML tags cleanly.
        text = re.sub(r"(?is)<(script|style).*?>.*?</\1>", " ", raw_html)
        text = re.sub(r"(?s)<[^>]+>", " ", text)
        text = re.sub(r"\s+", " ", text).strip()
        return {"ok": True, "url": str(resp.url), "text": text[:max_chars], "length": len(text)}
    except Exception as exc:
        return {"ok": False, "error": f"Could not fetch URL: {exc}"}
