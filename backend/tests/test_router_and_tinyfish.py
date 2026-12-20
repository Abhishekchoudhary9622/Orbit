from app.audio.tts import _clean_for_speech
from app.providers.tinyfish import TinyFishClient
from app.routing.router import route_command


def test_deterministic_local_app_routes_skip_llm():
    for phrase, expected_app in [
        ("Open Chrome", "chrome"),
        ("Open VS Code", "vs code"),
        ("Open Notepad", "notepad"),
        ("Launch Calculator", "calculator"),
    ]:
        decision = route_command(phrase)
        assert decision.category == "local_windows"
        assert decision.requires_llm is False
        assert decision.steps[0]["tool"] == "open_app"
        assert decision.steps[0]["params"]["app"] == expected_app


def test_deterministic_browser_site_and_search_routes_skip_llm():
    yt = route_command("Open YouTube")
    assert yt.category == "browser_navigation" and yt.requires_llm is False
    assert "youtube.com" in yt.steps[0]["params"]["url"]

    li = route_command("Open LinkedIn")
    assert li.category == "browser_navigation" and li.requires_llm is False
    assert "linkedin.com" in li.steps[0]["params"]["url"]

    gh = route_command("Open GitHub")
    assert gh.category == "browser_navigation" and gh.requires_llm is False
    assert "github.com" in gh.steps[0]["params"]["url"]

    search = route_command("Search the web for internships")
    assert search.category == "browser_navigation" and search.requires_llm is False
    assert "internships" in search.steps[0]["params"]["url"]

    combo = route_command("Open Chrome and search for internships")
    assert combo.category == "browser_navigation" and combo.requires_llm is False
    assert "internships" in combo.steps[0]["params"]["url"]


def test_deterministic_file_and_folder_routes_skip_llm():
    resume = route_command("Find my latest resume")
    assert resume.category == "file_operation" and resume.requires_llm is False
    assert resume.steps[0]["tool"] == "find_files"

    dl = route_command("Open my downloads folder")
    assert dl.category == "file_operation" and dl.requires_llm is False
    assert dl.steps[0]["tool"] == "open_folder"
    assert dl.steps[0]["params"]["folder"] == "downloads"


def test_screen_question_and_multistep_routing():
    screen = route_command("What is on my screen?")
    assert screen.category == "screen_understanding" and screen.requires_llm is True

    qa = route_command("Explain how async event loops work")
    assert qa.category == "general_question" and qa.requires_llm is True

    complex_task = route_command("Open my project and start the backend")
    assert complex_task.category == "multi_step_task" and complex_task.requires_llm is True


def test_tinyfish_optional_status_and_tts_sanitizer():
    client = TinyFishClient()
    st = client.status()
    assert st["mode"] == "cloud_browser_automation"
    assert "endpoint" in st

    spoken = _clean_for_speech("Opened https://example.com/secret?token=123 successfully!")
    assert "https://" not in spoken
    assert "the requested link" in spoken
