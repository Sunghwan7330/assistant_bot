import llm_engine
from llm_engine import clean_json_text, render_template, process_user_message, generate_daily_note_markdown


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


class _FakeResponse:
    def __init__(self, text):
        self.text = text


class _FlakyModels:
    """지정한 횟수만큼 실패한 뒤 성공하는 가짜 client.models."""

    def __init__(self, fail_times, success_text="# 합성된 일기"):
        self.fail_times = fail_times
        self.success_text = success_text
        self.calls = 0

    def generate_content(self, **kwargs):
        self.calls += 1
        if self.calls <= self.fail_times:
            raise RuntimeError("503 UNAVAILABLE")
        return _FakeResponse(self.success_text)


class _FakeClient:
    def __init__(self, fail_times, success_text="# 합성된 일기"):
        self.models = _FlakyModels(fail_times, success_text)


def test_generate_daily_note_markdown_retries_then_succeeds(monkeypatch):
    fake_client = _FakeClient(fail_times=2, success_text="# 합성된 일기")
    monkeypatch.setattr(llm_engine, "client", fake_client)
    monkeypatch.setattr(llm_engine.time, "sleep", lambda seconds: None)  # 재시도 대기 스킵

    result = generate_daily_note_markdown("2026-08-19", ["사실1"], [])

    assert result == "# 합성된 일기"
    assert fake_client.models.calls == 3  # 실패 2회 + 성공 1회


def test_generate_daily_note_markdown_falls_back_after_all_retries_fail(monkeypatch):
    fake_client = _FakeClient(fail_times=99)
    monkeypatch.setattr(llm_engine, "client", fake_client)
    monkeypatch.setattr(llm_engine.time, "sleep", lambda seconds: None)

    result = generate_daily_note_markdown("2026-08-19", ["사실1", "사실2"], [])

    assert result == "# 2026-08-19 일과 기록\n\n## 수집된 정보\n- 사실1\n- 사실2"
    assert fake_client.models.calls == 3  # 총 3회 시도 후 폴백
