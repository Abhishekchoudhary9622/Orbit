from pathlib import Path
from app.audio.transcriber import is_noise_or_hallucination
from app.discovery.registry import DiscoveryRegistry
from app.memory.preferences import PreferencesStore
from app.routing.router import route_command
from app.security.audit import AuditLogger


def test_whisper_hallucination_and_noise_filter():
    assert is_noise_or_hallucination("Thank you for your attention.") is True
    assert is_noise_or_hallucination("you know,") is True
    assert is_noise_or_hallucination("I speak a lot.") is True
    assert is_noise_or_hallucination(". . . . . . . .") is True
    assert is_noise_or_hallucination("uh") is True
    assert is_noise_or_hallucination("stop") is False
    assert is_noise_or_hallucination("cancel") is False
    assert is_noise_or_hallucination("Open Notepad") is False
    assert is_noise_or_hallucination("Find my latest resume") is False


def test_dynamic_discovery_resolve_exact_ambiguous_missing(tmp_path: Path):
    reg = DiscoveryRegistry()
    reg.last_full_scan_at = 1.0
    reg.last_process_scan_at = 9999999999.0
    reg.apps = {
        "visual_studio_code": {
            "id": "visual_studio_code", "name": "Visual Studio Code", "app_id": "Code",
            "exe_path": None, "launch_kind": "aumid", "installed": True, "launchable": True,
            "accessible": True, "running": False, "has_window": False, "pids": [], "windows": [],
            "sources": ["start_menu"], "risk_tier": "medium",
        },
        "visual_studio_2022": {
            "id": "visual_studio_2022", "name": "Visual Studio 2022", "app_id": "VS",
            "exe_path": None, "launch_kind": "aumid", "installed": True, "launchable": True,
            "accessible": True, "running": False, "has_window": False, "pids": [], "windows": [],
            "sources": ["start_menu"], "risk_tier": "medium",
        },
        "spotify": {
            "id": "spotify", "name": "Spotify", "app_id": "SpotifyAB",
            "exe_path": None, "launch_kind": "aumid", "installed": True, "launchable": True,
            "accessible": True, "running": False, "has_window": False, "pids": [], "windows": [],
            "sources": ["start_menu"], "risk_tier": "low",
        },
    }

    exact = reg.resolve_app("Spotify")
    assert exact["status"] == "exact" and exact["app"]["name"] == "Spotify"

    ambig = reg.resolve_app("Visual Studio")
    assert ambig["status"] == "ambiguous" and len(ambig["matches"]) == 2

    missing = reg.resolve_app("NonExistentAppXYZ")
    assert missing["status"] == "not_found"


def test_router_handles_cancel_followups_and_dynamic_apps():
    assert route_command("stop").intent == "cancel"
    assert route_command("never mind").intent == "cancel"

    ctx = {"last_hwnd": 1234, "prev_hwnd": 5678, "last_app_name": "Notepad", "last_files": [{"name": "resume.pdf", "path": "C:\\Users\\Demo\\Documents\\resume.pdf"}]}
    assert route_command("close it", context=ctx).steps[0]["tool"] == "close_window"
    assert route_command("switch back", context=ctx).steps[0]["tool"] == "activate_hwnd"
    assert route_command("open that", context=ctx).steps[0]["tool"] == "open_file"

    # Dynamic app not in any hardcoded catalog!
    dyn = route_command("Open Arduino IDE")
    assert dyn.category == "local_windows" and dyn.requires_llm is False
    assert dyn.steps[0]["tool"] == "open_app"
    assert dyn.steps[0]["params"]["app"] == "arduino ide"

    # User alias resolution
    aliased = route_command("open my browser", app_aliases={"my browser": "Google Chrome"})
    assert aliased.steps[0]["params"]["app"] == "Google Chrome"


def test_preferences_and_audit_redaction(tmp_path: Path):
    prefs = PreferencesStore(path=tmp_path / "prefs.json")
    prefs.record_workflow("Open Chrome")
    prefs.record_workflow("Open Chrome")
    assert prefs.get()["frequent_workflows"][0]["count"] == 2
    prefs.update({"app_aliases": {"notes": "Notepad"}})
    assert prefs.resolve_alias("notes") == "Notepad"
    prefs.clear()
    assert prefs.get()["frequent_workflows"] == []

    audit = AuditLogger(path=tmp_path / "audit.jsonl")
    audit.record("test", "Error AIzaSyAbCdEfGhIjKlMnOpQrStUvWxYz123456", meta={"api_key": "secret123", "app": "Chrome"})
    entries = audit.recent(5)
    assert len(entries) == 1
    assert "AIzaSy" not in entries[0]["summary"]
    assert "api_key" not in entries[0]["meta"]
    audit.clear()
    assert audit.recent(5) == []
