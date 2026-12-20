"""Centralized multi-provider AI manager with circuit breakers, Retry-After, backoff, dedup, and paid-failover guard."""
from __future__ import annotations

import asyncio
from dataclasses import dataclass, field
import hashlib
import time
from typing import Any

from app.config import settings
from app.providers.ollama import OllamaClient


@dataclass
class CircuitBreaker:
    failure_threshold: int = 3
    cooldown_seconds: float = 45.0
    consecutive_failures: int = 0
    open_until: float = 0.0
    last_status_code: int | None = None
    last_error: str | None = None

    def is_open(self) -> bool:
        return time.monotonic() < self.open_until

    def record_success(self) -> None:
        self.consecutive_failures = 0
        self.open_until = 0.0
        self.last_status_code = 200
        self.last_error = None

    def record_failure(self, error: str, status_code: int | None = None, retry_after_seconds: float | None = None) -> None:
        self.consecutive_failures += 1
        self.last_status_code = status_code
        self.last_error = error[:300]
        if retry_after_seconds and retry_after_seconds > 0:
            self.open_until = time.monotonic() + min(retry_after_seconds, 300.0)
        elif status_code in {401, 403, 429} or self.consecutive_failures >= self.failure_threshold:
            cooldown = min(self.cooldown_seconds * (2 ** max(0, self.consecutive_failures - self.failure_threshold)), 300.0)
            self.open_until = time.monotonic() + cooldown

    def as_dict(self) -> dict[str, Any]:
        remaining = max(0.0, round(self.open_until - time.monotonic(), 1)) if self.is_open() else 0.0
        return {
            "state": "open" if self.is_open() else "closed",
            "consecutive_failures": self.consecutive_failures,
            "cooldown_remaining_s": remaining,
            "last_status_code": self.last_status_code,
            "last_error": self.last_error,
        }


class QuotaBudget:
    """Tracks per-minute and daily request budgets honestly (never claims unlimited usage)."""

    def __init__(self, max_per_minute: int = 12, max_per_day: int = 500) -> None:
        self.max_per_minute = max_per_minute
        self.max_per_day = max_per_day
        self._minute_hits: list[float] = []
        self._day_key: str = time.strftime("%Y-%m-%d")
        self._day_hits: int = 0

    def _prune(self) -> None:
        now = time.monotonic()
        self._minute_hits = [t for t in self._minute_hits if now - t < 60.0]
        today = time.strftime("%Y-%m-%d")
        if today != self._day_key:
            self._day_key = today
            self._day_hits = 0

    def can_spend(self) -> tuple[bool, str | None]:
        self._prune()
        if len(self._minute_hits) >= self.max_per_minute:
            return False, f"Per-minute quota guard reached ({self.max_per_minute}/min)."
        if self._day_hits >= self.max_per_day:
            return False, f"Daily quota guard reached ({self.max_per_day}/day)."
        return True, None

    def spend(self) -> None:
        self._prune()
        self._minute_hits.append(time.monotonic())
        self._day_hits += 1

    def as_dict(self) -> dict[str, int]:
        self._prune()
        return {
            "minute_used": len(self._minute_hits),
            "minute_limit": self.max_per_minute,
            "day_used": self._day_hits,
            "day_limit": self.max_per_day,
        }


@dataclass
class ProviderEntry:
    provider_id: str
    name: str
    kind: str  # gemini | openai | ollama | custom
    paid: bool
    base_url: str
    configured: bool
    model: str
    breaker: CircuitBreaker = field(default_factory=CircuitBreaker)
    quota: QuotaBudget = field(default_factory=QuotaBudget)


class AIProviderManager:
    """Tracks all configured providers, enforces circuit breakers and paid-failover consent, and deduplicates requests."""

    def __init__(self, ollama: OllamaClient | None = None, gemini_pool: Any | None = None) -> None:
        self.ollama = ollama or OllamaClient()
        self.gemini_pool = gemini_pool
        self.allow_paid_failover: bool = False
        self.active_provider_id: str = "gemini" if "googleapis.com" in settings.model_api_base_url else "custom"
        self._dedup_cache: dict[str, tuple[float, Any]] = {}
        self._dedup_ttl_seconds: float = 3.0

        self.providers: dict[str, ProviderEntry] = {
            "gemini": ProviderEntry(
                provider_id="gemini",
                name="Google Gemini",
                kind="gemini",
                paid=False,  # User-configured API key (quota-limited; never claim unlimited)
                base_url=settings.model_api_base_url if "googleapis.com" in settings.model_api_base_url else "https://generativelanguage.googleapis.com/v1beta/openai/",
                configured=bool(settings.model_api_key.strip() and "googleapis.com" in settings.model_api_base_url),
                model=settings.model_name,
            ),
            "openai": ProviderEntry(
                provider_id="openai",
                name="OpenAI",
                kind="openai",
                paid=True,
                base_url="https://api.openai.com/v1",
                configured=bool(settings.model_api_key.strip() and "openai.com" in settings.model_api_base_url),
                model="gpt-4.1-mini",
            ),
            "ollama": ProviderEntry(
                provider_id="ollama",
                name="Ollama (Local AI)",
                kind="ollama",
                paid=False,
                base_url=self.ollama.base_url,
                configured=self.ollama.is_installed(),
                model=self.ollama.selected_model,
            ),
            "custom": ProviderEntry(
                provider_id="custom",
                name="OpenAI-Compatible",
                kind="custom",
                paid=True,
                base_url=settings.model_api_base_url,
                configured=bool(settings.model_api_key.strip() and "googleapis.com" not in settings.model_api_base_url and "openai.com" not in settings.model_api_base_url),
                model=settings.model_name,
            ),
        }

    def select_provider(self, provider_id: str, model_name: str | None = None, allow_paid_failover: bool | None = None) -> dict[str, Any]:
        pid = (provider_id or "").strip().lower()
        if pid not in self.providers:
            raise ValueError(f"Unknown provider '{provider_id}'.")
        self.active_provider_id = pid
        if model_name:
            self.providers[pid].model = model_name.strip()
            if pid == "ollama":
                self.ollama.selected_model = model_name.strip()
        if allow_paid_failover is not None:
            self.allow_paid_failover = bool(allow_paid_failover)
        return self.status()

    def record_success(self, provider_id: str) -> None:
        if provider_id in self.providers:
            self.providers[provider_id].breaker.record_success()

    def record_failure(self, provider_id: str, error: str, status_code: int | None = None, retry_after_seconds: float | None = None) -> None:
        if provider_id in self.providers:
            self.providers[provider_id].breaker.record_failure(error, status_code=status_code, retry_after_seconds=retry_after_seconds)

    def choose_failover(self, failed_provider_id: str) -> ProviderEntry | None:
        """Select a safe fallback provider. NEVER silently fails over to a paid provider without consent."""
        # Prefer free local Ollama first when available.
        ollama_entry = self.providers.get("ollama")
        if failed_provider_id != "ollama" and ollama_entry and self.ollama.last_check.get("connected") and not ollama_entry.breaker.is_open():
            return ollama_entry

        if not self.allow_paid_failover:
            return None

        for pid, entry in self.providers.items():
            if pid == failed_provider_id or not entry.configured or entry.breaker.is_open():
                continue
            return entry
        return None

    def dedup_key(self, namespace: str, text: str) -> str:
        norm = " ".join((text or "").casefold().split())
        return hashlib.sha1(f"{namespace}:{norm}".encode("utf-8")).hexdigest()

    def get_dedup(self, key: str) -> Any | None:
        item = self._dedup_cache.get(key)
        if not item:
            return None
        ts, value = item
        if time.monotonic() - ts <= self._dedup_ttl_seconds:
            return value
        self._dedup_cache.pop(key, None)
        return None

    def set_dedup(self, key: str, value: Any) -> None:
        self._dedup_cache[key] = (time.monotonic(), value)
        # Keep bounded
        if len(self._dedup_cache) > 64:
            cutoff = time.monotonic() - self._dedup_ttl_seconds
            self._dedup_cache = {k: v for k, v in self._dedup_cache.items() if v[0] >= cutoff}

    def status(self) -> dict[str, Any]:
        ollama_state = self.ollama.status()
        self.providers["ollama"].configured = bool(ollama_state.get("installed") or ollama_state.get("running"))
        self.providers["ollama"].model = ollama_state.get("selected_model") or ""
        gemini_keys_state = self.gemini_pool.status() if self.gemini_pool is not None else None
        if gemini_keys_state is not None:
            self.providers["gemini"].configured = gemini_keys_state["total_keys"] > 0
        return {
            "active_provider": self.active_provider_id,
            "allow_paid_failover": self.allow_paid_failover,
            "gemini_keys": gemini_keys_state,
            "providers": [
                {
                    "provider_id": p.provider_id,
                    "name": p.name,
                    "kind": p.kind,
                    "paid": p.paid,
                    "configured": p.configured,
                    "model": p.model,
                    "active": p.provider_id == self.active_provider_id,
                    "circuit_breaker": p.breaker.as_dict(),
                    "quota": p.quota.as_dict(),
                    "ollama": ollama_state if p.provider_id == "ollama" else None,
                    "keys_summary": (
                        {
                            "total": gemini_keys_state["total_keys"],
                            "eligible": gemini_keys_state["eligible_keys"],
                            "active_key_id": gemini_keys_state["active_key_id"],
                        }
                        if p.provider_id == "gemini" and gemini_keys_state is not None
                        else None
                    ),
                }
                for p in self.providers.values()
            ],
        }


def parse_retry_after(header_value: str | None) -> float | None:
    if not header_value:
        return None
    try:
        return max(0.0, min(float(header_value.strip()), 300.0))
    except ValueError:
        return None
