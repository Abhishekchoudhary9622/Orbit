"""Siri-style local wake-word detector & 12-state conversation machine (zero extra model deps).

Uses the existing single sounddevice stream + Faster-Whisper (only on short VAD-gated
utterances, never silence, never cloud audio) with fuzzy phonetic wake matching,
configurable acknowledgment phrases, echo/TTS guard, and multi-turn follow-up window.
"""
from __future__ import annotations

from dataclasses import dataclass
import enum
import re
import time
from typing import Any


class ConversationState(str, enum.Enum):
    STANDBY = "standby"
    WAKE_DETECTED = "wake_detected"
    ACKNOWLEDGING = "acknowledging"
    LISTENING = "listening"
    TRANSCRIBING = "transcribing"
    UNDERSTANDING = "understanding"
    PLANNING = "planning"
    EXECUTING = "executing"
    VERIFYING = "verifying"
    RESPONDING = "responding"
    INTERRUPTED = "interrupted"
    ERROR = "error"


# Common Faster-Whisper phonetic variants for "Hey ORBIT" so wake detection stays responsive.
_ORBIT_VARIANTS = (
    "hey orbit",
    "hey or bit",
    "hey orbet",
    "hey arbut",
    "hey arbat",
    "hey orbit.",
    "okay orbit",
    "ok orbit",
    "hi orbit",
    "a orbit",
)

DEFAULT_ACK_PHRASES = ("Hmm?", "Yes?", "I'm listening.")


def match_wake_phrase(transcript: str, phrase: str = "hey orbit") -> tuple[bool, str]:
    """Check if transcript starts with or contains the wake phrase (fuzzy for 'hey orbit').

    Returns (matched, trailing_command_text).
    If the user says "Hey ORBIT, open Notepad" in one breath, returns (True, "open Notepad").
    If the user says only "Hey ORBIT", returns (True, "").
    """
    raw = " ".join((transcript or "").strip().split())
    if not raw:
        return False, ""
    lower = raw.casefold()
    norm_target = " ".join((phrase or "hey orbit").strip().casefold().split())
    candidates: list[str] = [norm_target]
    if norm_target in {"hey orbit", "orbit"}:
        candidates.extend(_ORBIT_VARIANTS)
        if norm_target == "orbit":
            candidates.extend(("orbit", "or bit", "orbet"))

    for cand in candidates:
        clean_cand = cand.rstrip(".!?")
        if not clean_cand:
            continue
        pattern = rf"(?:^|[\s,.;:!?]){re.escape(clean_cand)}(?:[\s,.;:!?]+(.*)|$)"
        m = re.search(pattern, lower)
        if m:
            # Slice trailing command from original casing using match span.
            rest_start = m.start(1) if m.group(1) is not None else len(raw)
            trailing = raw[rest_start:].lstrip(" ,.;:!?-").strip()
            return True, trailing
    return False, ""


@dataclass
class ConversationTracker:
    """Manages explicit 12-state conversation transitions & multi-turn follow-up window."""

    state: ConversationState = ConversationState.STANDBY
    follow_up_window_seconds: float = 12.0
    command_timeout_seconds: float = 15.0
    active_until_mono: float = 0.0
    state_changed_at: float = 0.0
    wake_activations: int = 0
    false_wake_rejections: int = 0
    followup_commands: int = 0
    last_wake_ms: float | None = None
    last_ack_ms: float | None = None

    def transition(self, next_state: ConversationState) -> bool:
        if self.state == next_state:
            return False
        self.state = next_state
        self.state_changed_at = time.monotonic()
        return True

    def enter_wake(self, detection_ms: float | None = None) -> None:
        self.wake_activations += 1
        if detection_ms is not None:
            self.last_wake_ms = round(float(detection_ms), 1)
        self.transition(ConversationState.WAKE_DETECTED)

    def open_conversation_window(self, seconds: float | None = None) -> None:
        dur = self.follow_up_window_seconds if seconds is None else max(3.0, min(float(seconds), 60.0))
        self.active_until_mono = time.monotonic() + dur
        self.transition(ConversationState.LISTENING)

    def in_conversation_window(self) -> bool:
        return time.monotonic() < self.active_until_mono

    def close_conversation_window(self) -> None:
        self.active_until_mono = 0.0
        self.transition(ConversationState.STANDBY)

    def check_timeout(self) -> bool:
        """Return True if an active follow-up window expired and transitioned back to STANDBY."""
        if self.state == ConversationState.LISTENING and self.active_until_mono > 0 and not self.in_conversation_window():
            self.close_conversation_window()
            return True
        return False

    def snapshot(self) -> dict[str, Any]:
        remaining = max(0.0, round(self.active_until_mono - time.monotonic(), 1)) if self.in_conversation_window() else 0.0
        return {
            "conversation_state": self.state.value,
            "in_conversation_mode": self.in_conversation_window(),
            "follow_up_remaining_s": remaining,
            "follow_up_window_seconds": self.follow_up_window_seconds,
            "wake_activations": self.wake_activations,
            "false_wake_rejections": self.false_wake_rejections,
            "followup_commands": self.followup_commands,
            "last_wake_ms": self.last_wake_ms,
            "last_ack_ms": self.last_ack_ms,
        }
