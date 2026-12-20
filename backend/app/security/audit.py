"""Structured local JSONL audit log (no screenshots, secret-redacted, auto-rotates)."""
from __future__ import annotations

import json
from pathlib import Path
import time
from typing import Any

from app.config import settings
from app.inference.model_client import sanitize_error_message

AUDIT_PATH = Path(settings.data_dir) / "audit.jsonl"
MAX_BYTES = 1_048_576  # 1 MB rotation cap


class AuditLogger:
    def __init__(self, path: Path = AUDIT_PATH) -> None:
        self.path = path

    def record(self, event_type: str, summary: str, risk: str = "low", outcome: str = "ok", meta: dict[str, Any] | None = None) -> None:
        try:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            if self.path.exists() and self.path.stat().st_size > MAX_BYTES:
                backup = self.path.with_suffix(".prev.jsonl")
                if backup.exists():
                    backup.unlink()
                self.path.rename(backup)
            entry = {
                "at": time.time(),
                "event": str(event_type)[:60],
                "summary": sanitize_error_message(summary)[:320],
                "risk": risk,
                "outcome": outcome,
                "meta": {k: sanitize_error_message(str(v))[:160] for k, v in (meta or {}).items() if "key" not in k.lower() and "secret" not in k.lower() and "token" not in k.lower()},
            }
            with self.path.open("a", encoding="utf-8") as fh:
                fh.write(json.dumps(entry) + "\n")
        except Exception:
            pass

    def recent(self, limit: int = 40) -> list[dict[str, Any]]:
        if not self.path.exists():
            return []
        try:
            lines = self.path.read_text(encoding="utf-8", errors="replace").splitlines()
            items: list[dict[str, Any]] = []
            for line in reversed(lines[-limit:]):
                try:
                    items.append(json.loads(line))
                except json.JSONDecodeError:
                    continue
            return items
        except Exception:
            return []

    def clear(self) -> None:
        try:
            if self.path.exists():
                self.path.unlink()
        except Exception:
            pass
