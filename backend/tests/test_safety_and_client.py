import httpx2
from openai import (
    APITimeoutError,
    AuthenticationError,
    BadRequestError,
    InternalServerError,
    NotFoundError,
    PermissionDeniedError,
    RateLimitError,
)
from app.automation.windows_desktop import automation_capabilities, load_app_permissions
from app.inference.model_client import classify_model_error, detect_provider_name, sanitize_error_message
from app.safety.policy import classify_action_risk


def _make_response(status: int) -> httpx2.Response:
    req = httpx2.Request("POST", "https://generativelanguage.googleapis.com/v1beta/openai/chat/completions")
    return httpx2.Response(status, request=req)


def test_provider_detection():
    assert detect_provider_name("https://generativelanguage.googleapis.com/v1beta/openai/") == "Google Gemini"
    assert detect_provider_name("https://api.openai.com/v1") == "OpenAI"


def test_secret_redaction_strips_keys_and_tokens():
    leaked = "Error with AIzaSyAbCdEfGhIjKlMnOpQrStUvWxYz123456 and Bearer secretTokenValue999"
    cleaned = sanitize_error_message(leaked)
    assert "AIzaSy" not in cleaned
    assert "secretTokenValue999" not in cleaned
    assert "[REDACTED]" in cleaned


def test_classify_http_errors():
    resp400 = _make_response(400)
    resp401 = _make_response(401)
    resp403 = _make_response(403)
    resp404 = _make_response(404)
    resp429 = _make_response(429)
    resp503 = _make_response(503)

    assert classify_model_error(BadRequestError("bad param", response=resp400, body=None))[0] == 400
    assert classify_model_error(AuthenticationError("unauth", response=resp401, body=None))[0] == 401
    assert classify_model_error(PermissionDeniedError("denied", response=resp403, body=None))[0] == 403
    assert classify_model_error(NotFoundError("not found", response=resp404, body=None))[0] == 404
    assert classify_model_error(RateLimitError("rate limited", response=resp429, body=None))[0] == 429
    assert classify_model_error(InternalServerError("unavailable", response=resp503, body=None))[0] == 503
    req = httpx2.Request("POST", "https://example.com")
    code, msg = classify_model_error(APITimeoutError(request=req))
    assert code == 504 and "timeout" in msg.lower()


def test_risk_classification_enforces_approval_for_high_risk():
    pay = classify_action_risk("click", target="Confirm Payment", safe_auto_clicks=True)
    assert pay.level == "high"
    assert pay.requires_approval is True

    send = classify_action_risk("click", target="Send Email", safe_auto_clicks=True)
    assert send.level == "high"
    assert send.requires_approval is True

    delete = classify_action_risk("click", target="Delete account", safe_auto_clicks=True)
    assert delete.level == "high"
    assert delete.requires_approval is True

    scroll_manual = classify_action_risk("scroll", target="page", safe_auto_clicks=False)
    assert scroll_manual.level == "low"
    assert scroll_manual.requires_approval is True

    scroll_auto = classify_action_risk("scroll", target="page", safe_auto_clicks=True)
    assert scroll_auto.level == "low"
    assert scroll_auto.requires_approval is False

    typing = classify_action_risk("type_text", target="Search box", text="internships", safe_auto_clicks=True)
    assert typing.level == "medium"
    assert typing.requires_approval is True


def test_app_permissions_and_capabilities():
    perms = load_app_permissions()
    assert "chrome" in perms
    assert "vscode" in perms
    assert "explorer" in perms
    assert perms["terminal"]["allowed"] is False

    caps = automation_capabilities()
    assert "windows_uia" in caps
    assert "playwright_installed" in caps
    assert isinstance(caps["browser_automation_status"], str)
