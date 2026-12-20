import asyncio
from app.providers.manager import AIProviderManager, parse_retry_after
from app.providers.ollama import OllamaClient


def test_circuit_breaker_opens_and_blocks_repeated_failures():
    mgr = AIProviderManager(ollama=OllamaClient(base_url="http://127.0.0.1:19999"))
    mgr.record_failure("gemini", "HTTP 503 high demand", status_code=503)
    mgr.record_failure("gemini", "HTTP 503 high demand", status_code=503)
    assert mgr.providers["gemini"].breaker.is_open() is False
    mgr.record_failure("gemini", "HTTP 503 high demand", status_code=503)
    assert mgr.providers["gemini"].breaker.is_open() is True

    mgr.record_success("gemini")
    assert mgr.providers["gemini"].breaker.is_open() is False


def test_rate_limit_and_retry_after_open_breaker():
    mgr = AIProviderManager(ollama=OllamaClient(base_url="http://127.0.0.1:19999"))
    assert parse_retry_after("12") == 12.0
    assert parse_retry_after("invalid") is None
    mgr.record_failure("gemini", "HTTP 429 quota", status_code=429, retry_after_seconds=30.0)
    assert mgr.providers["gemini"].breaker.is_open() is True


def test_never_fails_over_to_paid_provider_without_consent():
    mgr = AIProviderManager(ollama=OllamaClient(base_url="http://127.0.0.1:19999"))
    mgr.providers["openai"].configured = True
    mgr.allow_paid_failover = False
    assert mgr.choose_failover("gemini") is None

    mgr.allow_paid_failover = True
    fb = mgr.choose_failover("gemini")
    assert fb is not None and fb.provider_id == "openai"


def test_request_deduplication():
    mgr = AIProviderManager(ollama=OllamaClient(base_url="http://127.0.0.1:19999"))
    key = mgr.dedup_key("task", "Open  Chrome")
    assert mgr.dedup_key("task", "open chrome") == key
    assert mgr.get_dedup(key) is None
    mgr.set_dedup(key, {"ok": True})
    assert mgr.get_dedup(key) == {"ok": True}


def test_ollama_offline_handled_gracefully():
    client = OllamaClient(base_url="http://127.0.0.1:19999")
    res = asyncio.run(client.probe(timeout=1.0))
    assert res["connected"] is False
    assert res["running"] is False
    assert res["last_error"] is not None
