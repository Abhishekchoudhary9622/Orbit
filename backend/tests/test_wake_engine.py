"""Unit tests for the Siri-style local wake-word engine, 12-state machine, and chimes."""
from __future__ import annotations

import time

from app.audio.tts import _synthesize_chime_wav
from app.audio.wake_engine import ConversationState, ConversationTracker, match_wake_phrase


def test_match_wake_phrase_variants_and_one_breath_command():
    assert match_wake_phrase("Hey ORBIT") == (True, "")
    assert match_wake_phrase("Hey orbit.") == (True, "")
    assert match_wake_phrase("Hey or bit, open Notepad") == (True, "open Notepad")
    assert match_wake_phrase("Okay orbit open Chrome") == (True, "open Chrome")
    assert match_wake_phrase("open the door please") == (False, "")
    assert match_wake_phrase("   ") == (False, "")
    # Custom wake phrase
    assert match_wake_phrase("Hey Jarvis check weather", "hey jarvis") == (True, "check weather")
    assert match_wake_phrase("Hey orbit", "hey jarvis") == (False, "")


def test_conversation_state_machine_and_followup_timeout():
    tracker = ConversationTracker(follow_up_window_seconds=0.15)
    assert tracker.state == ConversationState.STANDBY
    assert tracker.in_conversation_window() is False

    tracker.enter_wake(detection_ms=142.3)
    assert tracker.state == ConversationState.WAKE_DETECTED
    assert tracker.wake_activations == 1
    assert tracker.last_wake_ms == 142.3

    tracker.transition(ConversationState.ACKNOWLEDGING)
    assert tracker.state == ConversationState.ACKNOWLEDGING

    tracker.open_conversation_window(seconds=0.15)
    # Clamped minimum window is 3s inside open_conversation_window; simulate expiration directly.
    tracker.active_until_mono = time.monotonic() - 0.1
    assert tracker.check_timeout() is True
    assert tracker.state == ConversationState.STANDBY
    assert tracker.in_conversation_window() is False

    # Privacy mute closes conversation immediately.
    tracker.open_conversation_window(seconds=10.0)
    assert tracker.in_conversation_window() is True
    tracker.close_conversation_window()
    assert tracker.state == ConversationState.STANDBY
    assert tracker.in_conversation_window() is False


def test_chime_wav_synthesis_produces_valid_riff():
    for kind in ("wake", "listen", "success", "error"):
        wav_bytes = _synthesize_chime_wav(kind)
        assert wav_bytes[:4] == b"RIFF"
        assert wav_bytes[8:12] == b"WAVE"
        assert len(wav_bytes) > 1000
