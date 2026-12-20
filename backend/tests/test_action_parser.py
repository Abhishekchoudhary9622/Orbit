from app.inference.action_parser import CompletedActionParser, parse_full_response, validate_action_payload


def test_parser_handles_object_split_across_chunks():
    parser = CompletedActionParser()
    assert parser.feed('{"action": {"type": "cli') is None
    assert parser.feed('ck", "x": 0.5, "y": 0.4, "target": "Search \'box\'"') is None
    result = parser.feed(', "confidence": 0.92}, "done": false}')
    assert result is not None
    assert result["type"] == "click"
    assert result["x"] == 0.5
    assert result["confidence"] == 0.92


def test_parser_ignores_action_null():
    parser = CompletedActionParser()
    assert parser.feed('{"action": null, "done": true, "say": "All set"}') is None
    assert parser.null_action is True
    final = parser.finalize()
    assert final.action is None
    assert final.done is True
    assert final.say == "All set"
    assert final.error is None


def test_parser_only_emits_first_action_object():
    parser = CompletedActionParser()
    text = '{"action":{"type":"scroll","amount":2,"confidence":0.9},"done":false}'
    result = parser.feed(text)
    assert result == {"type": "scroll", "amount": 2, "confidence": 0.9}
    assert parser.feed(" more") is None


def test_parser_handles_markdown_fenced_json():
    raw = '```json\n{"action":{"type":"press_key","key":"enter","confidence":0.85},"done":false,"say":"Pressing Enter"}\n```'
    parsed = parse_full_response(raw)
    assert parsed.error is None
    assert parsed.action is not None
    assert parsed.action["type"] == "press_key"
    assert parsed.action["key"] == "enter"


def test_parser_rejects_malformed_json_safely():
    parser = CompletedActionParser()
    assert parser.feed('{"action": {"type": "click", "x": 0.5, "y": bad}}') is None
    assert parser.malformed is True
    final = parser.finalize()
    assert final.action is None
    assert final.error is not None


def test_parser_handles_escaped_quotes_and_braces():
    parser = CompletedActionParser()
    chunk = '{"action": {"type": "type_text", "text": "hello {world} \\"ok\\"", "confidence": 0.91}, "done": false}'
    result = parser.feed(chunk)
    assert result is not None
    assert result["text"] == 'hello {world} "ok"'


def test_validate_rejects_pixel_or_1000_scale_coordinates():
    action, err = validate_action_payload({
        "type": "click",
        "x": 501,
        "y": 501,
        "confidence": 0.95,
        "target": "Submit Form",
    })
    assert action is None
    assert err is not None
    assert "normalized" in err.lower()


def test_validate_rejects_unknown_action_type():
    action, err = validate_action_payload({"type": "rm_rf", "confidence": 0.99})
    assert action is None
    assert err is not None


def test_validate_accepts_valid_click_and_clamps_scroll():
    click, err = validate_action_payload({
        "type": "click",
        "x": 0.25,
        "y": 0.75,
        "confidence": 0.88,
        "target": "Address bar",
        "reason": "Focus URL bar",
    })
    assert err is None and click is not None
    assert click["x"] == 0.25 and click["y"] == 0.75

    scroll, err = validate_action_payload({"type": "scroll", "amount": 99, "confidence": 0.8})
    assert err is None and scroll is not None
    assert scroll["amount"] == 5
