from llm_engine import clean_json_text, render_template, process_user_message


def test_clean_json_text_strips_json_fence():
    raw = '```json\n{"a": 1}\n```'
    assert clean_json_text(raw) == '{"a": 1}'


def test_clean_json_text_strips_plain_fence():
    raw = '```\n{"a": 1}\n```'
    assert clean_json_text(raw) == '{"a": 1}'


def test_clean_json_text_passthrough_when_no_fence():
    raw = '{"a": 1}'
    assert clean_json_text(raw) == '{"a": 1}'


def test_render_template_substitutes_all_placeholders():
    template = "안녕 {name}, 오늘은 {date}입니다."
    result = render_template(template, name="성환", date="2026-08-19")
    assert result == "안녕 성환, 오늘은 2026-08-19입니다."


def test_render_template_leaves_unmatched_placeholder_untouched():
    template = "{known} / {unknown}"
    result = render_template(template, known="값")
    assert result == "값 / {unknown}"


def test_process_user_message_without_api_key_returns_safe_fallback():
    # conftest에서 GEMINI_API_KEY를 비워둬서 llm_engine.client는 None이다.
    # 이 경우 실제 API를 호출하지 않고 안내 메시지로 안전하게 폴백해야 한다.
    result = process_user_message(
        user_text="테스트",
        chat_history=[],
        today_facts=[],
        date_str="2026-08-19",
    )

    assert result["target_date"] == "2026-08-19"
    assert result["extracted_facts"] == []
    assert result["reminder_intent"] is None
    assert "GEMINI_API_KEY" in result["response_text"]
