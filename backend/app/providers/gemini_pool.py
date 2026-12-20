"""Multi-key Gemini pool with DPAPI persistence, round-robin rotation, per-key breakers, and failover.

Important policy note:
Multiple API keys do NOT guarantee additional Gemini quota — keys may share
project-level limits. Always respect Google API policies, Retry-After headers,
and cooldown backoff windows.
"""
from __future__ import annotations

from dataclasses import dataclass, field
import logging
import os
from pathlib import Path
import re
import threading
import time
from typing import Any, Awaitable, Callable, TypeVar

from openai import AsyncOpenAI

from app.config import ENV_FILE, settings
from app.providers.manager import CircuitBreaker
from app.security.dpapi_vault import DPAPIKeyVault, mask_secret

log = logging.getLogger("orbit.gemini_pool")

_NUMBERED_KEY_RE = re.compile(r"^GEMINI_API_KEY_(\d+)$", re.IGNORECASE)


def load_env_gemini_keys(env_file: Path | None = None, environ: dict[str, str] | None = None) -> list[tuple[str, str]]:
    """Load backend-only Gemini keys from GEMINI_API_KEY_1..N, GEMINI_API_KEY, and MODEL_API_KEY.

    Returns deduplicated (label, secret) tuples in deterministic order without ever logging values.
    """
    source_env: dict[str, str] = {}
    target_file = env_file if env_file is not None else ENV_FILE
    if target_file.exists():
        try:
            for line in target_file.read_text(encoding="utf-8", errors="replace").splitlines():
                stripped = line.strip()
                if not stripped or stripped.startswith("#") or "=" not in stripped:
                    continue
                k, _, v = stripped.partition("=")
                key_name = k.strip()
                val = v.strip().strip('"').strip("'")
                if key_name and val:
                    source_env[key_name] = val
        except OSError:
            pass
    # Process environment overrides .env file.
    for k, v in (environ if environ is not None else os.environ).items():
        if v and str(v).strip():
            source_env[k] = str(v).strip()

    numbered: list[tuple[int, str, str]] = []
    for k, v in source_env.items():
        m = _NUMBERED_KEY_RE.match(k)
        if m:
            numbered.append((int(m.group(1)), k.upper(), v))
    numbered.sort(key=lambda item: item[0])

    ordered: list[tuple[str, str]] = []
    seen_secrets: set[str] = set()
    for _idx, name, secret in numbered:
        if secret not in seen_secrets:
            seen_secrets.add(secret)
            ordered.append((name, secret))

    for fallback_name in ("GEMINI_API_KEY", "MODEL_API_KEY"):
        val = source_env.get(fallback_name, "").strip()
        if val and val not in seen_secrets:
            seen_secrets.add(val)
            ordered.append((fallback_name, val))
    return ordered

T = TypeVar("T")

QUOTA_POLICY_NOTE = (
    "Multiple API keys do not guarantee additional quota; keys may share project-level limits. "
    "Requests are routed via round-robin across healthy keys with Retry-After and cooldown backoff."
)

RETRYABLE_STATUS_CODES = {401, 403, 429, 500, 502, 503, 504}


@dataclass
class GeminiKeyRecord:
    key_id: str
    label: str
    secret: str
    source: str  # dpapi | env | credential_manager
    enabled: bool = True
    created_at: float = field(default_factory=time.time)
    validated: bool | None = None
    last_validated_at: float | None = None
    last_used_at: float | None = None
    last_latency_ms: float | None = None
    requests_ok: int = 0
    requests_failed: int = 0
    rate_limit_hits: int = 0
    quota_hint: str | None = None
    breaker: CircuitBreaker = field(default_factory=lambda: CircuitBreaker(failure_threshold=2, cooldown_seconds=45.0))

    def is_eligible(self) -> bool:
        return self.enabled and bool(self.secret.strip()) and not self.breaker.is_open()

    def public_view(self, active_key_id: str | None) -> dict[str, Any]:
        return {
            "key_id": self.key_id,
            "label": self.label,
            "masked": mask_secret(self.secret),
            "source": self.source,
            "removable": self.source == "dpapi",
            "enabled": self.enabled,
            "eligible": self.is_eligible(),
            "active": self.key_id == active_key_id,
            "validated": self.validated,
            "last_validated_at": self.last_validated_at,
            "last_used_at": self.last_used_at,
            "last_latency_ms": self.last_latency_ms,
            "requests_ok": self.requests_ok,
            "requests_failed": self.requests_failed,
            "rate_limit_hits": self.rate_limit_hits,
            "quota_hint": self.quota_hint,
            "created_at": self.created_at,
            "circuit_breaker": self.breaker.as_dict(),
        }


class GeminiKeyPool:
    """Manages multiple Gemini API keys securely with round-robin selection & per-key health."""

    def __init__(
        self,
        vault: DPAPIKeyVault | None = None,
        base_url: str | None = None,
        env_key: str | None = None,
        env_source: str = "backend_env",
        load_from_env: bool = True,
    ) -> None:
        self.vault = vault or DPAPIKeyVault()
        self.base_url = (base_url or settings.model_api_base_url).strip()
        self._keys: dict[str, GeminiKeyRecord] = {}
        self._order: list[str] = []
        self._cursor: int = 0
        self._active_key_id: str | None = None
        self._clients: dict[str, AsyncOpenAI] = {}
        self._lock = threading.Lock()
        self._env_source = env_source
        self._load(env_key if env_key is not None else settings.model_api_key, load_from_env=load_from_env)

    def _load(self, env_key: str, load_from_env: bool = True) -> None:
        self._keys.clear()
        self._order.clear()
        # 1. Load backend-only environment keys (GEMINI_API_KEY_1..N, GEMINI_API_KEY, MODEL_API_KEY).
        if load_from_env:
            for idx, (label, secret) in enumerate(load_env_gemini_keys(), start=1):
                kid = f"env-{label.lower()}"
                if any(rec.secret == secret for rec in self._keys.values()):
                    continue
                self._keys[kid] = GeminiKeyRecord(
                    key_id=kid,
                    label=label,
                    secret=secret,
                    source="backend_env",
                    enabled=True,
                )
                self._order.append(kid)

        # 2. Merge optional explicit env_key (used by unit tests with env_key="").
        cleaned_env = (env_key or "").strip()
        if cleaned_env and not any(rec.secret == cleaned_env for rec in self._keys.values()):
            self._keys["env-default"] = GeminiKeyRecord(
                key_id="env-default",
                label="MODEL_API_KEY",
                secret=cleaned_env,
                source=self._env_source,
                enabled=True,
            )
            self._order.insert(0, "env-default")

        # 3. Merge optional DPAPI vault entries without duplicating secrets.
        for item in self.vault.load_all():
            kid = str(item.get("key_id") or "")
            secret = str(item.get("secret") or "").strip()
            if not kid or not secret:
                continue
            if any(rec.secret == secret for rec in self._keys.values()):
                continue
            self._keys[kid] = GeminiKeyRecord(
                key_id=kid,
                label=str(item.get("label") or f"Gemini Key ({mask_secret(secret)})"),
                secret=secret,
                source="dpapi",
                enabled=bool(item.get("enabled", True)),
                created_at=float(item.get("created_at") or time.time()),
            )
            self._order.append(kid)

        if self._order and self._active_key_id not in self._keys:
            self._active_key_id = self._order[0]

    def reload_env_keys(self) -> int:
        self._load(settings.model_api_key, load_from_env=True)
        return len(self._keys)

    def all_secrets(self) -> list[str]:
        return [rec.secret for rec in self._keys.values() if rec.secret]

    def compact_status(self, connected_hint: bool | None = None) -> str:
        """Return strictly one compact label for the UI (no keys, no counts, no internals)."""
        if not self._keys:
            return "Not Configured"
        enabled = [r for r in self._keys.values() if r.enabled]
        if not enabled:
            return "Not Configured"
        if any(r.is_eligible() for r in enabled):
            if connected_hint is True:
                return "Connected"
            if any(r.requests_ok > 0 or r.validated is True for r in enabled):
                return "Connected"
            if connected_hint is False and any(r.requests_failed > 0 for r in enabled):
                return "Temporarily Unavailable"
            return "Connected"
        # All enabled keys are currently in cooldown.
        if any(r.breaker.last_status_code == 429 or r.rate_limit_hits > 0 for r in enabled):
            return "Rate Limited"
        return "Temporarily Unavailable"

    def sync_env_key(self, env_key: str, source: str = "backend_env") -> None:
        self._env_source = source
        cleaned = (env_key or "").strip()
        if not cleaned:
            self._keys.pop("env-default", None)
            self._order = [k for k in self._order if k != "env-default"]
            return
        if "env-default" in self._keys:
            if self._keys["env-default"].secret != cleaned:
                old = self._clients.pop("env-default", None)
                if old is not None:
                    # Caller closes if needed; mark replaced.
                    pass
                self._keys["env-default"].secret = cleaned
            self._keys["env-default"].source = source
        elif not any(rec.secret == cleaned for rec in self._keys.values()):
            self._keys["env-default"] = GeminiKeyRecord(
                key_id="env-default",
                label="Default (Env / CredMgr)",
                secret=cleaned,
                source=source,
                enabled=True,
            )
            self._order.insert(0, "env-default")
        if self._active_key_id is None and self._order:
            self._active_key_id = self._order[0]

    def get_key(self, key_id: str) -> GeminiKeyRecord | None:
        return self._keys.get(key_id)

    def get_client(self, key_id: str) -> AsyncOpenAI | None:
        rec = self._keys.get(key_id)
        if rec is None or not rec.secret.strip():
            return None
        client = self._clients.get(key_id)
        if client is None:
            client = AsyncOpenAI(
                api_key=rec.secret,
                base_url=self.base_url,
                timeout=settings.model_timeout_seconds,
                max_retries=0,
            )
            self._clients[key_id] = client
        return client

    def select_next(self, exclude_ids: set[str] | None = None) -> GeminiKeyRecord | None:
        """Thread-safe fair round-robin selection (skips disabled & cooling keys)."""
        excluded = exclude_ids or set()
        with self._lock:
            n = len(self._order)
            if n == 0:
                return None
            for offset in range(n):
                idx = (self._cursor + offset) % n
                kid = self._order[idx]
                if kid in excluded:
                    continue
                rec = self._keys.get(kid)
                if rec is not None and rec.is_eligible():
                    self._cursor = (idx + 1) % n
                    self._active_key_id = kid
                    return rec
            return None

    def key_index(self, key_id: str) -> int:
        with self._lock:
            try:
                return self._order.index(key_id) + 1
            except ValueError:
                return 0

    def eligible_count(self) -> int:
        return sum(1 for rec in self._keys.values() if rec.is_eligible())

    def total_count(self) -> int:
        return len(self._keys)

    def record_success(self, key_id: str, latency_ms: float | None = None, quota_hint: str | None = None) -> None:
        rec = self._keys.get(key_id)
        if rec is None:
            return
        rec.requests_ok += 1
        rec.last_used_at = time.time()
        if latency_ms is not None:
            rec.last_latency_ms = round(float(latency_ms), 1)
        if quota_hint:
            rec.quota_hint = quota_hint[:120]
        rec.breaker.record_success()
        self._active_key_id = key_id

    def record_failure(
        self,
        key_id: str,
        error: str,
        status_code: int | None = None,
        retry_after_seconds: float | None = None,
        quota_hint: str | None = None,
    ) -> None:
        with self._lock:
            rec = self._keys.get(key_id)
            if rec is None:
                return
            rec.requests_failed += 1
            rec.last_used_at = time.time()
            if status_code == 429:
                rec.rate_limit_hits += 1
            if quota_hint:
                rec.quota_hint = quota_hint[:120]
            # Per-status tuned cooldown: never keep transient timeouts locked out unnecessarily.
            effective_retry = retry_after_seconds
            if effective_retry is None:
                if status_code in {401, 403}:
                    effective_retry = 120.0
                elif status_code == 429:
                    effective_retry = 30.0
                elif status_code in {500, 502, 503, 504} and rec.breaker.consecutive_failures + 1 >= rec.breaker.failure_threshold:
                    effective_retry = 15.0
            rec.breaker.record_failure(error, status_code=status_code, retry_after_seconds=effective_retry)
            idx = self._order.index(key_id) + 1 if key_id in self._order else 0
            state_str = "open" if rec.breaker.is_open() else "closed"
        log.warning(
            "Gemini Key #%d (%s) failed: status=%s breaker=%s (secret never logged)",
            idx, rec.label, status_code, state_str,
        )

    def record_validation(
        self,
        key_id: str,
        ok: bool,
        latency_ms: float | None = None,
        status_code: int | None = None,
        error: str | None = None,
    ) -> None:
        rec = self._keys.get(key_id)
        if rec is None:
            return
        rec.validated = ok
        rec.last_validated_at = time.time()
        if latency_ms is not None:
            rec.last_latency_ms = round(float(latency_ms), 1)
        if ok:
            rec.breaker.record_success()
        else:
            rec.breaker.record_failure(error or "Validation failed", status_code=status_code)

    def add_key(self, label: str, secret: str, enabled: bool = True) -> dict[str, Any]:
        cleaned = (secret or "").strip()
        if any(rec.secret == cleaned for rec in self._keys.values()):
            raise ValueError("This API key is already configured.")
        stored = self.vault.add(label=label, secret=cleaned, enabled=enabled)
        rec = GeminiKeyRecord(
            key_id=stored["key_id"],
            label=stored["label"],
            secret=stored["secret"],
            source="dpapi",
            enabled=stored["enabled"],
            created_at=stored["created_at"],
        )
        self._keys[rec.key_id] = rec
        self._order.append(rec.key_id)
        if self._active_key_id is None:
            self._active_key_id = rec.key_id
        return rec.public_view(self._active_key_id)

    def update_key(self, key_id: str, label: str | None = None, enabled: bool | None = None) -> dict[str, Any] | None:
        rec = self._keys.get(key_id)
        if rec is None:
            return None
        if rec.source == "dpapi":
            self.vault.update(key_id, label=label, enabled=enabled)
        if label is not None and label.strip():
            rec.label = " ".join(label.strip().split())[:60]
        if enabled is not None:
            rec.enabled = bool(enabled)
        return rec.public_view(self._active_key_id)

    async def remove_key(self, key_id: str) -> bool:
        rec = self._keys.get(key_id)
        if rec is None or rec.source != "dpapi":
            return False
        removed = self.vault.remove(key_id)
        if not removed:
            return False
        self._keys.pop(key_id, None)
        self._order = [k for k in self._order if k != key_id]
        client = self._clients.pop(key_id, None)
        if client is not None:
            try:
                await client.close()
            except Exception:
                pass
        if self._active_key_id == key_id:
            self._active_key_id = self._order[0] if self._order else None
        return True

    async def execute_with_failover(
        self,
        operation: Callable[[GeminiKeyRecord], Awaitable[T]],
        classify_error: Callable[[Exception], tuple[int | None, str]],
        extract_retry_after: Callable[[Exception], float | None] | None = None,
        max_attempts: int | None = None,
    ) -> tuple[T, str]:
        """Run an operation on ONE eligible key; fail over sequentially only on retryable errors.

        Never duplicates requests concurrently across multiple keys.
        Returns (result, key_id_used).
        """
        limit = max_attempts if max_attempts is not None else max(1, self.eligible_count())
        tried: set[str] = set()
        last_exc: Exception | None = None
        for _ in range(limit):
            rec = self.select_next(exclude_ids=tried)
            if rec is None:
                break
            tried.add(rec.key_id)
            t0 = time.perf_counter()
            try:
                res = await operation(rec)
                elapsed_ms = (time.perf_counter() - t0) * 1000.0
                self.record_success(rec.key_id, latency_ms=elapsed_ms)
                return res, rec.key_id
            except Exception as exc:
                last_exc = exc
                status_code, safe_msg = classify_error(exc)
                retry_after = extract_retry_after(exc) if extract_retry_after else None
                self.record_failure(rec.key_id, safe_msg, status_code=status_code, retry_after_seconds=retry_after)
                if status_code not in RETRYABLE_STATUS_CODES:
                    raise
        if last_exc is not None:
            raise last_exc
        raise RuntimeError("No eligible Gemini API key is available (all keys disabled or in cooldown).")

    async def close_all(self) -> None:
        for client in list(self._clients.values()):
            try:
                await client.close()
            except Exception:
                pass
        self._clients.clear()

    def status(self) -> dict[str, Any]:
        keys_view = [self._keys[k].public_view(self._active_key_id) for k in self._order if k in self._keys]
        return {
            "active_key_id": self._active_key_id,
            "total_keys": len(keys_view),
            "eligible_keys": self.eligible_count(),
            "storage": self.vault.storage_kind(),
            "strategy": "round_robin_with_health_backoff",
            "policy_note": QUOTA_POLICY_NOTE,
            "keys": keys_view,
        }


# Clear alias matching architecture naming.
GeminiKeyManager = GeminiKeyPool
