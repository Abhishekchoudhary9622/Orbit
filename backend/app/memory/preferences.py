"""User-controlled local personalization & approved workflow memory (no secrets, no screenshots)."""
from __future__ import annotations

import json
from pathlib import Path
import time
from typing import Any

from app.config import settings

PREFS_PATH = Path(settings.data_dir) / "preferences.json"

DEFAULT_PREFERENCES: dict[str, Any] = {
    "voice_mode": "off",  # off | continuous | wake_word
    "mic_permission_granted": False,
    "mic_muted": False,
    "offline_mode": False,
    "tts_enabled": True,
    "wake_word_phrase": "hey orbit",
    "preferred_model": "",
    "preferred_provider": "gemini",
    "allow_paid_failover": False,
    "auto_start_on_login": False,
    "app_aliases": {
        "my browser": "Google Chrome",
        "my editor": "Visual Studio Code",
    },
    "frequent_workflows": [],
    "updated_at": None,
}


class PreferencesStore:
    def __init__(self, path: Path = PREFS_PATH) -> None:
        self.path = path
        self.data: dict[str, Any] = dict(DEFAULT_PREFERENCES)
        self.data["app_aliases"] = dict(DEFAULT_PREFERENCES["app_aliases"])
        self.data["frequent_workflows"] = []
        self._load()

    def _load(self) -> None:
        try:
            if self.path.exists():
                loaded = json.loads(self.path.read_text(encoding="utf-8"))
                if isinstance(loaded, dict):
                    for key in DEFAULT_PREFERENCES:
                        if key in loaded:
                            self.data[key] = loaded[key]
        except Exception:
            pass

    def _save(self) -> None:
        try:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            self.data["updated_at"] = time.time()
            self.path.write_text(json.dumps(self.data, indent=2), encoding="utf-8")
        except Exception:
            pass

    def get(self) -> dict[str, Any]:
        return {
            **self.data,
            "app_aliases": dict(self.data.get("app_aliases") or {}),
            "frequent_workflows": list(self.data.get("frequent_workflows") or []),
        }

    def update(self, patch: dict[str, Any]) -> dict[str, Any]:
        allowed = {
            "voice_mode", "mic_permission_granted", "mic_muted", "offline_mode", "tts_enabled",
            "wake_word_phrase", "preferred_model", "preferred_provider",
            "allow_paid_failover", "auto_start_on_login",
        }
        for key in allowed:
            if key in patch and patch[key] is not None:
                self.data[key] = patch[key]
        if isinstance(patch.get("app_aliases"), dict):
            cleaned: dict[str, str] = {}
            for k, v in patch["app_aliases"].items():
                kk = str(k).strip().casefold()[:40]
                vv = str(v).strip()[:80]
                if kk and vv:
                    cleaned[kk] = vv
            self.data["app_aliases"] = cleaned
        self._save()
        return self.get()

    def record_workflow(self, instruction: str) -> None:
        text = " ".join((instruction or "").strip().split())[:120]
        if len(text) < 3:
            return
        workflows: list[dict[str, Any]] = list(self.data.get("frequent_workflows") or [])
        existing = next((w for w in workflows if w.get("instruction", "").casefold() == text.casefold()), None)
        if existing:
            existing["count"] = int(existing.get("count", 1)) + 1
            existing["last_used"] = time.time()
        else:
            workflows.append({"instruction": text, "count": 1, "last_used": time.time()})
        workflows.sort(key=lambda w: (-int(w.get("count", 1)), -float(w.get("last_used", 0))))
        self.data["frequent_workflows"] = workflows[:15]
        self._save()

    def resolve_alias(self, phrase: str) -> str | None:
        aliases = self.data.get("app_aliases") or {}
        return aliases.get((phrase or "").strip().casefold())

    def clear(self) -> dict[str, Any]:
        self.data = {
            **DEFAULT_PREFERENCES,
            "app_aliases": dict(DEFAULT_PREFERENCES["app_aliases"]),
            "frequent_workflows": [],
        }
        self._save()
        return self.get()
