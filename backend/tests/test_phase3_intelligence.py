from app.audio.transcriber import NoiseFloorTracker
from app.automation.browser import BrowserController
from app.discovery.registry import DiscoveryRegistry
from app.providers.manager import QuotaBudget
from app.routing.router import route_command
from app.safety.policy import classify_action_risk


def test_fuzzy_discovery_typo_tolerance_and_ambiguity():
    reg = DiscoveryRegistry()
    reg.last_full_scan_at = 1.0
    reg.last_process_scan_at = 9999999999.0
    reg.apps = {
        "calculator": {
            "id": "calculator", "name": "Calculator", "app_id": "Calc",
            "exe_path": None, "launch_kind": "aumid", "installed": True, "launchable": True,
            "accessible": True, "running": False, "has_window": False, "pids": [], "windows": [],
            "sources": ["start_menu"], "risk_tier": "low",
        },
        "arduino_ide": {
            "id": "arduino_ide", "name": "Arduino IDE", "app_id": "Arduino",
            "exe_path": None, "launch_kind": "aumid", "installed": True, "launchable": True,
            "accessible": True, "running": False, "has_window": False, "pids": [], "windows": [],
            "sources": ["start_menu"], "risk_tier": "low",
        },
    }
    typo = reg.resolve_app("calclator")
    assert typo["status"] == "exact" and typo["app"]["name"] == "Calculator"

    missing = reg.resolve_app("TotallyUnknownApp987")
    assert missing["status"] == "not_found"


def test_contextual_window_and_ordinal_followups():
    ctx = {
        "last_hwnd": 4242,
        "last_app_name": "Notepad",
        "last_ambiguous_matches": [
            {"name": "Visual Studio"},
            {"name": "Visual Studio Code"},
        ],
    }
    assert route_command("minimize it", context=ctx).steps[0]["params"]["mode"] == "minimize"
    assert route_command("maximize it", context=ctx).steps[0]["params"]["mode"] == "maximize"
    assert route_command("restore it", context=ctx).steps[0]["params"]["mode"] == "restore"

    pick2 = route_command("open the second one", context=ctx)
    assert pick2.intent == "open_app"
    assert pick2.steps[0]["params"]["app"] == "Visual Studio Code"

    assert route_command("volume up").steps[0]["tool"] == "system_volume"
    assert route_command("mute volume").steps[0]["params"]["action"] == "mute"


def test_adaptive_noise_floor_tracks_fan_noise():
    tracker = NoiseFloorTracker(base_min_rms=0.020)
    t0 = tracker.threshold()
    for _ in range(80):
        tracker.update(0.015, speech_active=False)
    assert tracker.threshold() > t0


def test_quota_budget_enforces_limits():
    q = QuotaBudget(max_per_minute=2, max_per_day=5)
    assert q.can_spend()[0] is True
    q.spend()
    q.spend()
    ok, msg = q.can_spend()
    assert ok is False and msg is not None
    assert "minute" in msg.lower()


def test_browser_controller_enforces_approval_on_sensitive_actions():
    bc = BrowserController()
    caps = bc.capabilities()
    assert caps["form_submit_requires_approval"] is True
    req, _ = bc.requires_approval("submit_form", "Submit job application")
    assert req is True
    req_pay, _ = bc.requires_approval("click", "Complete purchase")
    assert req_pay is True
    assert classify_action_risk("set_window_state", target="minimize").requires_approval is False
