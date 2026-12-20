import asyncio
from pathlib import Path

from app.core.events import EventHub
from app.core.state import RuntimeState
from app.discovery.registry import DiscoveryRegistry
from app.execution.runner import ActionExecutor
from app.inference.model_client import classify_error_category
from app.memory.preferences import PreferencesStore
from app.providers.ollama import OllamaClient
from app.providers.tinyfish import TinyFishClient
from app.routing.router import route_command
from app.security.audit import AuditLogger
from app.tasks.engine import TaskEngine


def test_error_category_distinguishes_credentials_quota_rate_and_software():
    assert classify_error_category(401, "Unauthorized") == "invalid_credentials"
    assert classify_error_category(403, "Forbidden") == "invalid_credentials"
    assert classify_error_category(429, "You exceeded your current quota") == "quota_exhausted"
    assert classify_error_category(429, "Too many requests") == "rate_limited"
    assert classify_error_category(504, "Network timeout") == "timeout"
    assert classify_error_category(None, "Ollama is not installed.") == "missing_software"
    assert classify_error_category(None, "MODEL_API_KEY is missing") == "not_configured"
    assert classify_error_category(None, "Connection refused") == "network_offline"


def test_offline_mode_blocks_cloud_llm_but_allows_local_windows_routes(tmp_path: Path):
    async def _run():
        events = EventHub()
        state = RuntimeState(events)
        state.offline_mode = True
        queue = asyncio.Queue()
        executor = ActionExecutor(state, queue)
        engine = TaskEngine(
            state=state,
            executor=executor,
            get_model=lambda: None,
            discovery=DiscoveryRegistry(),
            preferences=PreferencesStore(path=tmp_path / "prefs.json"),
            audit=AuditLogger(path=tmp_path / "audit.jsonl"),
            tinyfish=TinyFishClient(),
        )
        # Cloud-dependent prompt must be skipped cleanly without calling any LLM.
        res_cloud = await engine.start_task("Explain quantum computing", source="text")
        assert res_cloud["task_id"] == "offline"
        assert "offline mode" in res_cloud["summary"].casefold()

        # Local deterministic routes require zero LLM and work fully offline!
        assert route_command("Open Notepad").requires_llm is False
        assert route_command("Open Calculator").requires_llm is False
        assert route_command("Find my latest resume").requires_llm is False
        assert route_command("minimize it", context={"last_hwnd": 100}).requires_llm is False
        assert route_command("volume up").requires_llm is False

    asyncio.run(_run())


def test_missing_ollama_and_unconfigured_tinyfish_do_not_break_startup():
    oll = OllamaClient(base_url="http://127.0.0.1:19999")
    res = asyncio.run(oll.probe(timeout=0.8))
    assert res["connected"] is False
    assert res["error_category"] in {"missing_software", "network_offline"}

    tf = TinyFishClient()
    assert tf.status()["mode"] == "cloud_browser_automation"
