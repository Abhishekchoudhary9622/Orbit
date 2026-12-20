import json
import re
from dataclasses import dataclass
from typing import Any

ALLOWED_ACTION_TYPES = frozenset({"click", "scroll", "type_text", "press_key", "hotkey"})


def strip_code_fences(text: str) -> str:
    cleaned = text.strip()
    if cleaned.startswith("```"):
        cleaned = re.sub(r"^```(?:json)?\s*", "", cleaned, flags=re.IGNORECASE)
        cleaned = re.sub(r"\s*```$", "", cleaned)
    return cleaned.strip()


def validate_action_payload(payload: Any) -> tuple[dict[str, Any] | None, str | None]:
    """Strictly validate a structured model action object before queueing."""
    if payload is None:
        return None, None
    if not isinstance(payload, dict):
        return None, "Action payload must be a JSON object"

    action_type = str(payload.get("type", "")).lower().strip()
    if action_type not in ALLOWED_ACTION_TYPES:
        return None, f"Unsupported action type: {action_type!r}"

    try:
        confidence = float(payload.get("confidence", 0.0))
    except (TypeError, ValueError):
        return None, "Action confidence must be a number"
    if not (0.0 <= confidence <= 1.0):
        return None, f"Action confidence {confidence} is outside [0.0, 1.0]"

    normalized: dict[str, Any] = {
        "type": action_type,
        "confidence": round(confidence, 4),
        "target": str(payload.get("target", "") or "").strip()[:120],
        "reason": str(payload.get("reason", "") or "").strip()[:240],
    }

    if action_type == "click":
        try:
            x = float(payload["x"])
            y = float(payload["y"])
        except (KeyError, TypeError, ValueError):
            return None, "Click action requires numeric normalized x and y coordinates"
        if not (0.0 <= x <= 1.0 and 0.0 <= y <= 1.0):
            return None, f"Click coordinates ({x}, {y}) must be normalized within [0.0, 1.0]"
        normalized["x"] = x
        normalized["y"] = y
    elif action_type == "scroll":
        try:
            amount = int(float(payload.get("amount", 0)))
        except (TypeError, ValueError):
            return None, "Scroll action requires an integer amount"
        normalized["amount"] = max(-5, min(5, amount))
    elif action_type == "type_text":
        text = str(payload.get("text", "") or "")
        if not text:
            return None, "type_text action requires non-empty text"
        normalized["text"] = text
    elif action_type == "press_key":
        key = str(payload.get("key", "") or "").lower().strip()
        if not key:
            return None, "press_key action requires a key name"
        normalized["key"] = key
    elif action_type == "hotkey":
        raw_keys = payload.get("keys")
        if not isinstance(raw_keys, list) or not raw_keys:
            return None, "hotkey action requires a non-empty list of keys"
        normalized["keys"] = [str(k).lower().strip() for k in raw_keys[:4] if str(k).strip()]
        if not normalized["keys"]:
            return None, "hotkey action keys cannot be empty"

    return normalized, None


@dataclass(slots=True)
class ParsedResponse:
    action: dict[str, Any] | None
    done: bool
    say: str
    error: str | None = None
    raw_text: str = ""


def parse_full_response(text: str) -> ParsedResponse:
    """Parse and validate a complete JSON model response."""
    cleaned = strip_code_fences(text or "")
    if not cleaned:
        return ParsedResponse(action=None, done=False, say="", error="Empty model response", raw_text=text or "")
    try:
        payload = json.loads(cleaned)
    except json.JSONDecodeError as exc:
        return ParsedResponse(action=None, done=False, say="", error=f"Malformed JSON: {exc.msg}", raw_text=cleaned)
    if not isinstance(payload, dict):
        return ParsedResponse(action=None, done=False, say="", error="Response root must be a JSON object", raw_text=cleaned)

    done = bool(payload.get("done", False))
    say = str(payload.get("say", "") or "").strip()[:300]
    raw_action = payload.get("action")
    if raw_action is None:
        return ParsedResponse(action=None, done=done, say=say, error=None, raw_text=cleaned)

    action, err = validate_action_payload(raw_action)
    if err:
        return ParsedResponse(action=None, done=done, say=say, error=err, raw_text=cleaned)
    return ParsedResponse(action=action, done=done, say=say, error=None, raw_text=cleaned)


class CompletedActionParser:
    """Extract the first fully streamed JSON object under the top-level `action` key.

    Safely buffers partial chunks, ignores `action: null`, handles markdown fences
    and escaped characters, and flags malformed JSON without raising.
    """

    def __init__(self) -> None:
        self.buffer = ""
        self.search_from = 0
        self.started = False
        self.depth = 0
        self.in_string = False
        self.escape = False
        self.object_start = -1
        self.finished = False
        self.malformed = False
        self.error: str | None = None
        self.null_action = False

    def feed(self, text: str) -> dict | None:
        if not text:
            return None
        self.buffer += text
        if self.finished:
            return None

        if not self.started:
            if not self.null_action and re.search(r'"action"\s*:\s*null\b', self.buffer):
                self.null_action = True
            match = re.search(r'"action"\s*:\s*\{', self.buffer)
            if not match:
                return None
            self.object_start = self.buffer.find("{", match.start())
            self.started = True
            self.depth = 1
            self.in_string = False
            self.escape = False
            self.search_from = self.object_start + 1

        for index in range(self.search_from, len(self.buffer)):
            char = self.buffer[index]
            if self.in_string:
                if self.escape:
                    self.escape = False
                elif char == "\\":
                    self.escape = True
                elif char == '"':
                    self.in_string = False
                continue
            if char == '"':
                self.in_string = True
            elif char == "{":
                self.depth += 1
            elif char == "}":
                self.depth -= 1
                if self.depth == 0:
                    self.finished = True
                    raw = self.buffer[self.object_start : index + 1]
                    try:
                        parsed = json.loads(raw)
                        if not isinstance(parsed, dict):
                            self.malformed = True
                            self.error = "Streamed action was not a JSON object"
                            return None
                        return parsed
                    except json.JSONDecodeError as exc:
                        self.malformed = True
                        self.error = f"Malformed streamed action JSON: {exc.msg}"
                        return None
        self.search_from = len(self.buffer)
        return None

    def finalize(self) -> ParsedResponse:
        """Interpret the full buffered response once the stream finishes."""
        return parse_full_response(self.buffer)
