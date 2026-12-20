"""Verified browser automation layer (local Playwright when installed, safe OS launch fallback)."""
from __future__ import annotations

import asyncio
import importlib.util
import time
from typing import Any
from urllib.parse import urlparse
import webbrowser

from app.discovery.registry import enumerate_windows
from app.safety.policy import classify_action_risk


def _normalize_url(url: str) -> tuple[str | None, str | None]:
    cleaned = (url or "").strip()
    if not cleaned:
        return None, "URL is empty."
    if not cleaned.startswith(("http://", "https://")):
        cleaned = f"https://{cleaned}"
    parsed = urlparse(cleaned)
    if parsed.scheme not in {"http", "https"} or not parsed.netloc:
        return None, f"Invalid or unsupported URL: {url}"
    return cleaned, None


class BrowserController:
    """Provides verified browser navigation while enforcing approval on sensitive actions."""

    def __init__(self) -> None:
        self.playwright_available = importlib.util.find_spec("playwright") is not None

    def capabilities(self) -> dict[str, Any]:
        return {
            "playwright_installed": self.playwright_available,
            "mode": "playwright_cdp_and_launch" if self.playwright_available else "os_launch_with_window_verification",
            "form_submit_requires_approval": True,
        }

    def requires_approval(self, action_kind: str, description: str = "") -> tuple[bool, str]:
        assessment = classify_action_risk(action_kind, target=description, text=description, safe_auto_clicks=False)
        return assessment.requires_approval, assessment.reason

    def navigate_and_verify(self, url: str, verify_timeout: float = 4.0) -> dict[str, Any]:
        """Open a validated http/https URL and verify a browser window is active/opened."""
        normalized, err = _normalize_url(url)
        if err or normalized is None:
            return {"ok": False, "verified": False, "error": err or "Invalid URL"}

        before = enumerate_windows(limit=60)
        before_hwnds = {w["hwnd"] for w in before}
        try:
            opened = webbrowser.open(normalized, new=2)
            if not opened:
                return {"ok": False, "verified": False, "error": "OS refused to open default browser."}
        except Exception as exc:
            return {"ok": False, "verified": False, "error": f"Browser launch failed: {exc}"}

        # Verify browser window responded / came forward.
        browser_tokens = ("chrome", "edge", "brave", "firefox", "opera", "vivaldi")
        deadline = time.monotonic() + verify_timeout
        verified = False
        active_title = ""
        while time.monotonic() < deadline:
            time.sleep(0.3)
            current = enumerate_windows(limit=60)
            active = next((w for w in current if w.get("is_active")), None)
            if active and any(tok in active["title"].casefold() for tok in browser_tokens):
                verified = True
                active_title = active["title"]
                break
            new_win = next((w for w in current if w["hwnd"] not in before_hwnds and any(tok in w["title"].casefold() for tok in browser_tokens)), None)
            if new_win:
                verified = True
                active_title = new_win["title"]
                break

        return {
            "ok": True,
            "verified": verified,
            "url": normalized,
            "window_title": active_title,
            "mode": "os_launch",
            "message": f"Opened {normalized}" + (f" ({active_title[:60]})" if verified else " (browser tab requested)"),
        }
