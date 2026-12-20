"""Optional local Ollama AI provider (gracefully offline when not installed)."""
from __future__ import annotations

import shutil
import time
from typing import Any

import httpx2


class OllamaClient:
    def __init__(self, base_url: str = "http://127.0.0.1:11434") -> None:
        self.base_url = base_url.rstrip("/")
        self.selected_model: str = ""
        self.last_check: dict[str, Any] = {
            "provider_id": "ollama",
            "name": "Ollama (Local AI)",
            "installed": self.is_installed(),
            "running": False,
            "connected": False,
            "paid": False,
            "models": [],
            "selected_model": "",
            "latency_ms": None,
            "last_error": None,
            "checked_at": None,
        }

    def is_installed(self) -> bool:
        return shutil.which("ollama") is not None

    async def probe(self, timeout: float = 2.5) -> dict[str, Any]:
        """Detect whether Ollama daemon is reachable and enumerate local models."""
        installed = self.is_installed()
        started = time.perf_counter()
        try:
            async with httpx2.AsyncClient(timeout=timeout) as http:
                resp = await http.get(f"{self.base_url}/api/tags")
            latency_ms = round((time.perf_counter() - started) * 1000.0, 1)
            if resp.status_code != 200:
                self.last_check.update({
                    "installed": installed,
                    "running": False,
                    "connected": False,
                    "models": [],
                    "latency_ms": latency_ms,
                    "last_error": f"HTTP {resp.status_code} from local Ollama daemon.",
                    "checked_at": time.time(),
                })
                return dict(self.last_check)
            data = resp.json()
            models = [str(m.get("name", "")).strip() for m in data.get("models", []) if m.get("name")]
            if not self.selected_model and models:
                self.selected_model = models[0]
            self.last_check.update({
                "installed": installed or True,
                "running": True,
                "connected": bool(models),
                "models": models,
                "selected_model": self.selected_model,
                "latency_ms": latency_ms,
                "last_error": None if models else "Ollama is running but no local models are pulled yet.",
                "checked_at": time.time(),
            })
            return dict(self.last_check)
        except Exception:
            self.last_check.update({
                "installed": installed,
                "running": False,
                "connected": False,
                "models": [],
                "latency_ms": None,
                "error_category": "missing_software" if not installed else "network_offline",
                "last_error": "Ollama is not installed (optional — local Windows actions still work)." if not installed else "Ollama is installed but daemon is offline.",
                "checked_at": time.time(),
            })
            return dict(self.last_check)

    async def generate(self, prompt: str, system: str = "", model: str | None = None, timeout: float = 30.0) -> dict[str, Any]:
        target_model = (model or self.selected_model).strip()
        if not target_model:
            return {"ok": False, "error": "No local Ollama model selected."}
        started = time.perf_counter()
        payload: dict[str, Any] = {
            "model": target_model,
            "prompt": prompt,
            "stream": False,
        }
        if system:
            payload["system"] = system
        try:
            async with httpx2.AsyncClient(timeout=timeout) as http:
                resp = await http.post(f"{self.base_url}/api/generate", json=payload)
            latency_ms = round((time.perf_counter() - started) * 1000.0, 1)
            if resp.status_code != 200:
                return {"ok": False, "error": f"Ollama HTTP {resp.status_code}", "latency_ms": latency_ms}
            data = resp.json()
            return {
                "ok": True,
                "text": str(data.get("response", "")).strip(),
                "model": target_model,
                "latency_ms": latency_ms,
            }
        except Exception as exc:
            return {
                "ok": False,
                "error": f"Local Ollama inference failed: {exc}",
                "latency_ms": round((time.perf_counter() - started) * 1000.0, 1),
            }

    def status(self) -> dict[str, Any]:
        return {**self.last_check, "installed": self.is_installed() or self.last_check.get("running", False)}
