"""Optional TinyFish cloud browser automation provider.

Official endpoints documented by TinyFish:
- Agent SSE Automation API: POST https://agent.tinyfish.ai/v1/automation/run-sse
- Browser Session API:      POST https://api.browser.tinyfish.ai
Authentication header:      X-API-Key: <TINYFISH_API_KEY>

Local Windows operations never depend on TinyFish.
"""
from __future__ import annotations

import asyncio
import json
import time
from typing import Any, Awaitable, Callable

import httpx2
from app.config import settings


def _redact(text: str) -> str:
    cleaned = str(text or "")
    key = settings.tinyfish_api_key.strip()
    if key:
        cleaned = cleaned.replace(key, "[REDACTED]")
    return cleaned.strip()[:360]


class TinyFishClient:
    def __init__(self) -> None:
        self.base_url = settings.tinyfish_base_url.rstrip("/")
        self.browser_url = settings.tinyfish_browser_url.rstrip("/")
        self.timeout = settings.tinyfish_timeout_seconds
        self.last_status: dict[str, Any] = {
            "configured": self.is_configured(),
            "connected": False,
            "provider": "TinyFish Cloud Browser",
            "mode": "cloud_browser_automation",
            "endpoint": f"{self.base_url}/v1/automation/run-sse",
            "latency_ms": None,
            "last_error": None if self.is_configured() else "TINYFISH_API_KEY is not set (optional).",
            "checked_at": None,
            "runs_completed": 0,
            "runs_failed": 0,
        }

    def is_configured(self) -> bool:
        return bool(settings.tinyfish_api_key.strip())

    def status(self) -> dict[str, Any]:
        return {
            **self.last_status,
            "configured": self.is_configured(),
        }

    async def test_connection(self) -> dict[str, Any]:
        """Verify TinyFish key/reachability safely without leaking credentials."""
        if not self.is_configured():
            self.last_status.update({
                "configured": False,
                "connected": False,
                "latency_ms": None,
                "error_category": "not_configured",
                "last_error": "Optional TINYFISH_API_KEY is not configured in backend/.env.",
                "checked_at": time.time(),
            })
            return self.status()

        headers = {"X-API-Key": settings.tinyfish_api_key.strip()}
        started = time.perf_counter()
        try:
            async with httpx2.AsyncClient(timeout=12.0) as http:
                resp = await http.get(f"{self.base_url}/v1/runs", headers=headers)
            latency_ms = round((time.perf_counter() - started) * 1000.0, 1)
            if resp.status_code in {200, 201, 204}:
                self.last_status.update({
                    "configured": True,
                    "connected": True,
                    "latency_ms": latency_ms,
                    "last_error": None,
                    "checked_at": time.time(),
                })
            elif resp.status_code in {401, 403}:
                self.last_status.update({
                    "configured": True,
                    "connected": False,
                    "latency_ms": latency_ms,
                    "error_category": "invalid_credentials",
                    "last_error": f"HTTP {resp.status_code}: TinyFish API key rejected or unauthorized.",
                    "checked_at": time.time(),
                })
            elif resp.status_code == 404:
                # Host is reachable and auth check passed even if list endpoint path differs.
                self.last_status.update({
                    "configured": True,
                    "connected": True,
                    "latency_ms": latency_ms,
                    "last_error": None,
                    "checked_at": time.time(),
                })
            else:
                self.last_status.update({
                    "configured": True,
                    "connected": False,
                    "latency_ms": latency_ms,
                    "last_error": f"HTTP {resp.status_code}: {_redact(resp.text)}",
                    "checked_at": time.time(),
                })
        except Exception as exc:
            self.last_status.update({
                "configured": True,
                "connected": False,
                "latency_ms": round((time.perf_counter() - started) * 1000.0, 1),
                "last_error": _redact(str(exc)),
                "checked_at": time.time(),
            })
        return self.status()

    async def run_automation_sse(
        self,
        url: str,
        goal: str,
        on_event: Callable[[dict[str, Any]], Awaitable[None]] | None = None,
        cancel_event: asyncio.Event | None = None,
    ) -> dict[str, Any]:
        """Run a cloud browser workflow via TinyFish SSE endpoint with cancellation support."""
        if not self.is_configured():
            return {
                "ok": False,
                "error": "TinyFish is not configured. Set TINYFISH_API_KEY in backend/.env to enable cloud browser automation.",
                "events": [],
            }

        endpoint = f"{self.base_url}/v1/automation/run-sse"
        headers = {
            "Content-Type": "application/json",
            "X-API-Key": settings.tinyfish_api_key.strip(),
            "Accept": "text/event-stream",
        }
        payload = {"url": url, "goal": goal}
        events: list[dict[str, Any]] = []
        streaming_url: str | None = None
        final_result: Any = None
        started = time.perf_counter()

        try:
            async with httpx2.AsyncClient(timeout=self.timeout) as http:
                async with http.stream("POST", endpoint, headers=headers, json=payload) as resp:
                    if resp.status_code >= 400:
                        body = await resp.aread()
                        self.last_status["runs_failed"] += 1
                        return {
                            "ok": False,
                            "status_code": resp.status_code,
                            "error": f"TinyFish HTTP {resp.status_code}: {_redact(body.decode('utf-8', errors='replace'))}",
                            "events": events,
                        }
                    async for line in resp.aiter_lines():
                        if cancel_event is not None and cancel_event.is_set():
                            return {"ok": False, "cancelled": True, "error": "TinyFish automation cancelled by user.", "events": events}
                        if not line or not line.startswith("data:"):
                            continue
                        raw_data = line[5:].strip()
                        if not raw_data or raw_data == "[DONE]":
                            continue
                        try:
                            evt = json.loads(raw_data)
                        except json.JSONDecodeError:
                            evt = {"type": "PROGRESS", "message": raw_data[:240]}
                        events.append(evt)
                        if evt.get("streaming_url"):
                            streaming_url = str(evt["streaming_url"])
                        if evt.get("type") == "COMPLETE" or "result" in evt:
                            final_result = evt.get("result") or evt.get("data") or evt
                        if on_event is not None:
                            await on_event(evt)
            self.last_status["runs_completed"] += 1
            return {
                "ok": True,
                "mode": "cloud_browser_automation",
                "provider": "TinyFish",
                "url": url,
                "goal": goal,
                "streaming_url": streaming_url,
                "result": final_result,
                "events_count": len(events),
                "duration_ms": round((time.perf_counter() - started) * 1000.0, 1),
            }
        except Exception as exc:
            self.last_status["runs_failed"] += 1
            return {
                "ok": False,
                "error": _redact(str(exc)),
                "events": events,
                "duration_ms": round((time.perf_counter() - started) * 1000.0, 1),
            }
