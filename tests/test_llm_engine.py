import os
import shutil

import pytest
from datetime import datetime

from app import llm_engine
from app.config import OBSIDIAN_VAULT_PATH
from app.llm_engine import (
    LLMJsonError,
    clean_json_text,
    parse_llm_json,
    render_template,
    process_user_message,
    evaluate_proactive_checkin,
    generate_daily_note_markdown,
)


async def _no_op_async_sleep(seconds):
    """재시도 사이에 await하는 asyncio.sleep을 대체 — 실제로 기다리지 않는다."""
    return None


def test_clean_json_text_strips_json_fence():
    raw = '```json\n{"a": 1}\n```'
    assert clean_json_text(raw) == '{"a": 1}'


def test_clean_json_text_strips_plain_fence():
    raw = '```\n{"a": 1}\n```'
    assert clean_json_text(raw) == '{"a": 1}'


def test_clean_json_text_passthrough_when_no_fence():
    raw = '{"a": 1}'
    assert clean_json_text(raw) == '{"a": 1}'


def test_parse_llm_json_accepts_raw_control_characters_in_strings():
    # 실제 회귀: LLM이 response_text 값 안에 줄바꿈을 이스케이프 없이 그냥 넣어서
    # json.loads가 "Invalid control character"로 죽고 그 대화 턴이 통째로 유실됐다
    # (2026-09-04 20:25). strict=False로 살려낸다.
    raw = '{"response_text": "첫 줄\n둘째 줄", "extracted_facts": ["산책함"]}'
    parsed = parse_llm_json(raw)
    assert parsed["response_text"] == "첫 줄\n둘째 줄"
    assert parsed["extracted_facts"] == ["산책함"]


def test_parse_llm_json_extracts_object_wrapped_in_prose():
    raw = '네, 아래와 같습니다:\n{"response_text": "네!"}\n필요하면 말씀해 주세요.'
    assert parse_llm_json(raw) == {"response_text": "네!"}


def test_parse_llm_json_still_strips_code_fence():
    raw = '```json\n{"response_text": "네!"}\n```'
    assert parse_llm_json(raw) == {"response_text": "네!"}


def test_parse_llm_json_raises_when_top_level_is_not_an_object():
    # 호출부가 res_json["target_date"]에서 엉뚱한 TypeError를 맞기 전에 여기서 걸러야 한다.
    with pytest.raises(LLMJsonError):
        parse_llm_json('"그냥 문자열"')


def test_parse_llm_json_raises_on_unrecoverable_text():
    with pytest.raises(LLMJsonError):
        parse_llm_json("이건 JSON이 아닙니다")


def test_render_template_substitutes_all_placeholders():
    template = "안녕 {name}, 오늘은 {date}입니다."
    result = render_template(template, name="태민", date="2026-08-19")
    assert result == "안녕 태민, 오늘은 2026-08-19입니다."


def test_render_template_leaves_unmatched_placeholder_untouched():
    template = "{known} / {unknown}"
    result = render_template(template, known="값")
    assert result == "값 / {unknown}"


async def test_process_user_message_without_api_key_returns_safe_fallback():
    # conftest에서 GEMINI_API_KEY/ANTHROPIC_API_KEY를 둘 다 비워둬서
    # llm_engine.provider.available은 False다. 이 경우 실제 API를 호출하지
    # 않고 안내 메시지로 안전하게 폴백해야 한다.
    result = await process_user_message(
        user_text="테스트",
        chat_history=[],
        today_facts=[],
        date_str="2026-08-19",
    )

    assert result["target_date"] == "2026-08-19"
    assert result["extracted_facts"] == []
    assert result["reminder_intent"] is None
    assert "LLM API 키" in result["response_text"]


class _FakeProvider:
    """generate_text/generate_with_tools 호출 시 미리 정해둔 텍스트를 그대로
    돌려주는 가짜 provider (툴을 전혀 안 쓰는, 즉 대부분의 평범한 메시지에
    해당하는 경우를 흉내낸다). llm_engine이 실제로 보낸 prompt/json_mode/tools를
    기록해서 검증에 쓸 수 있다."""

    available = True

    def __init__(self, response_text):
        self.response_text = response_text
        self.last_prompt = None
        self.last_json_mode = None
        self.last_tools = None

    def generate_text(self, prompt, json_mode=False):
        self.last_prompt = prompt
        self.last_json_mode = json_mode
        return self.response_text

    def generate_with_tools(self, prompt, tools, tool_executor, max_rounds=3, require_tool=False):
        self.last_prompt = prompt
        self.last_tools = tools
        return self.response_text


async def test_process_user_message_returns_parsed_json_on_success(monkeypatch):
    fake_provider = _FakeProvider(
        '{"response_text": "안녕하세요!", "target_date": "2026-08-19", '
        '"extracted_facts": ["아침 산책함"], "reminder_intent": null}'
    )
    monkeypatch.setattr(llm_engine, "provider", fake_provider)

    result = await process_user_message(
        user_text="아침에 산책했어요",
        chat_history=[],
        today_facts=[],
        date_str="2026-08-19",
    )

    assert result == {
        "response_text": "안녕하세요!",
        "target_date": "2026-08-19",
        "extracted_facts": ["아침 산책함"],
        "reminder_intent": None,
    }
    tool_names = {t["name"] for t in fake_provider.last_tools}
    assert {"read_daily_note", "read_wiki_page"} <= tool_names  # 툴이 실제로 전달됐는지


async def test_process_user_message_defaults_target_date_when_llm_omits_it(monkeypatch):
    fake_provider = _FakeProvider(
        '{"response_text": "네!", "extracted_facts": [], "reminder_intent": null}'
    )
    monkeypatch.setattr(llm_engine, "provider", fake_provider)

    result = await process_user_message(
        user_text="ㅇㅇ",
        chat_history=[],
        today_facts=[],
        date_str="2026-08-19",
    )

    assert result["target_date"] == "2026-08-19"


async def test_process_user_message_falls_back_on_malformed_json(monkeypatch):
    fake_provider = _FakeProvider("이건 JSON이 아닙니다")
    monkeypatch.setattr(llm_engine, "provider", fake_provider)
    monkeypatch.setattr(llm_engine.asyncio, "sleep", _no_op_async_sleep)  # 재시도 1회 대기 스킵

    result = await process_user_message(
        user_text="테스트",
        chat_history=[],
        today_facts=[],
        date_str="2026-08-19",
    )

    assert result["response_text"] == "죄송합니다, 대화 처리 중 오류가 발생했습니다."
    assert result["target_date"] == "2026-08-19"
    assert result["extracted_facts"] == []


async def test_process_user_message_injects_matched_wiki_pages_into_prompt(monkeypatch):
    # wiki_reader.search_wiki 자체는 tests/test_wiki_reader.py에서 따로 검증하니,
    # 여기서는 llm_engine이 그 결과를 실제로 프롬프트에 꽂아 넣는지만 확인한다.
    monkeypatch.setattr(
        llm_engine,
        "search_wiki",
        lambda query: [{"title": "한도레", "content": "- 2020-05 결혼"}],
    )
    fake_provider = _FakeProvider(
        '{"response_text": "네", "extracted_facts": [], "reminder_intent": null}'
    )
    monkeypatch.setattr(llm_engine, "provider", fake_provider)

    await process_user_message(
        user_text="한도레 잘 지내?",
        chat_history=[],
        today_facts=[],
        date_str="2026-08-19",
    )

    assert "한도레" in fake_provider.last_prompt
    assert "2020-05 결혼" in fake_provider.last_prompt


async def test_process_user_message_retries_once_then_succeeds(monkeypatch):
    # generate_with_tools를 쓰는 _FlakyToolProvider로 503 등 일시적 실패 후
    # 재시도(1회, 3초 후)해서 성공하는 경로를 검증한다.
    fake_provider = _FlakyToolProvider(
        fail_times=1,
        success_text='{"response_text": "안녕하세요!", "extracted_facts": [], "reminder_intent": null}',
    )
    monkeypatch.setattr(llm_engine, "provider", fake_provider)
    monkeypatch.setattr(llm_engine.asyncio, "sleep", _no_op_async_sleep)

    result = await process_user_message(
        user_text="테스트",
        chat_history=[],
        today_facts=[],
        date_str="2026-08-19",
    )

    assert result["response_text"] == "안녕하세요!"
    assert fake_provider.calls == 2  # 실패 1회 + 성공 1회


async def test_process_user_message_passes_working_tool_executor(monkeypatch, tmp_path):
    # generate_with_tools에 실제로 동작하는 tool_executor가 전달되는지 확인한다
    # (bot_tools.execute_tool -> obsidian_writer.read_daily_note까지 실제 파일 I/O로).
    import os
    from app.config import OBSIDIAN_VAULT_PATH

    daily_notes_dir = os.path.join(OBSIDIAN_VAULT_PATH, "Daily Notes")
    os.makedirs(daily_notes_dir, exist_ok=True)
    with open(os.path.join(daily_notes_dir, "2026-08-15.md"), "w", encoding="utf-8") as f:
        f.write("# 2026-08-15 일과 기록\n- 본가에서 가족들과 시간을 보냄")

    captured = {}

    class _ToolCallingProvider:
        available = True

        def generate_with_tools(self, prompt, tools, tool_executor, max_rounds=3, require_tool=False):
            captured["result"] = tool_executor("read_daily_note", {"date": "2026-08-15"})
            return '{"response_text": "확인했어요", "extracted_facts": [], "reminder_intent": null}'

    monkeypatch.setattr(llm_engine, "provider", _ToolCallingProvider())

    await process_user_message(
        user_text="8월 15일 일기 알려줘",
        chat_history=[],
        today_facts=[],
        date_str="2026-08-19",
    )

    assert "본가에서 가족들과 시간을 보냄" in captured["result"]


async def test_evaluate_proactive_checkin_includes_schedule_context_in_prompt(monkeypatch):
    monkeypatch.setattr(
        llm_engine,
        "get_schedule_context",
        lambda: "### 다가오는 일정\n- 2026-08-22 (토): 친구 모임",
    )
    fake_provider = _FakeProvider(
        '{"should_send": true, "message_to_send": "내일 모임 있으시죠?"}'
    )
    monkeypatch.setattr(llm_engine, "provider", fake_provider)

    result = await evaluate_proactive_checkin(
        checkin_topic="퇴근 및 저녁 일정 확인",
        today_facts=[],
        chat_history=[],
    )

    assert result == {"should_send": True, "message_to_send": "내일 모임 있으시죠?"}
    assert "2026-08-22" in fake_provider.last_prompt
    assert "친구 모임" in fake_provider.last_prompt


async def test_evaluate_proactive_checkin_retries_then_succeeds(monkeypatch):
    fake_provider = _FlakyProvider(
        fail_times=2,
        success_text='{"should_send": true, "message_to_send": "저녁 뭐 드셨어요?"}',
    )
    monkeypatch.setattr(llm_engine, "provider", fake_provider)
    monkeypatch.setattr(llm_engine.asyncio, "sleep", _no_op_async_sleep)

    result = await evaluate_proactive_checkin(
        checkin_topic="퇴근 및 저녁 일정 확인",
        today_facts=[],
        chat_history=[],
    )

    assert result == {"should_send": True, "message_to_send": "저녁 뭐 드셨어요?"}
    assert fake_provider.calls == 3  # 실패 2회 + 성공 1회 (daily_note와 동일 백오프 횟수)


class _FlakyToolProvider:
    """generate_with_tools 버전의 _FlakyProvider — 지정 횟수만큼 실패한 뒤 성공한다."""

    available = True

    def __init__(self, fail_times, success_text):
        self.fail_times = fail_times
        self.success_text = success_text
        self.calls = 0

    def generate_with_tools(self, prompt, tools, tool_executor, max_rounds=3, require_tool=False):
        self.calls += 1
        if self.calls <= self.fail_times:
            raise RuntimeError("503 UNAVAILABLE")
        return self.success_text


class _FlakyProvider:
    """지정한 횟수만큼 실패한 뒤 성공하는 가짜 provider."""

    available = True

    def __init__(self, fail_times, success_text="# 합성된 일기"):
        self.fail_times = fail_times
        self.success_text = success_text
        self.calls = 0

    def generate_text(self, prompt, json_mode=False):
        self.calls += 1
        if self.calls <= self.fail_times:
            raise RuntimeError("503 UNAVAILABLE")
        return self.success_text


async def test_generate_daily_note_markdown_retries_then_succeeds(monkeypatch):
    fake_provider = _FlakyProvider(fail_times=2, success_text="# 합성된 일기")
    monkeypatch.setattr(llm_engine, "provider", fake_provider)
    monkeypatch.setattr(llm_engine.asyncio, "sleep", _no_op_async_sleep)  # 재시도 대기 스킵

    result = await generate_daily_note_markdown("2026-08-19", ["사실1"], [])

    assert result.markdown == "# 합성된 일기"
    assert result.is_fallback is False  # 호출부는 이걸 보고 덮어쓸지 정한다
    assert fake_provider.calls == 3  # 실패 2회 + 성공 1회


async def test_generate_daily_note_markdown_falls_back_after_all_retries_fail(monkeypatch):
    fake_provider = _FlakyProvider(fail_times=99)
    monkeypatch.setattr(llm_engine, "provider", fake_provider)
    monkeypatch.setattr(llm_engine.asyncio, "sleep", _no_op_async_sleep)

    result = await generate_daily_note_markdown("2026-08-19", ["사실1", "사실2"], [])

    assert result.markdown == "# 2026-08-19 일과 기록\n\n## 수집된 정보\n- 사실1\n- 사실2"
    # 이 플래그가 없던 시절, 소급 갱신이 이 본문으로 멀쩡한 과거 일기를 덮어썼다.
    assert result.is_fallback is True
    assert fake_provider.calls == 3  # 총 3회 시도 후 폴백


class _SleepRecorder:
    """asyncio.sleep을 대체하면서 '몇 초로 호출됐는지'를 기록한다 (실제로는 안 기다림)."""

    def __init__(self):
        self.calls = []

    async def __call__(self, seconds):
        self.calls.append(seconds)


async def test_process_user_message_does_not_back_off_on_json_parse_failure(monkeypatch):
    # 파싱 실패는 프로바이더가 멀쩡하다는 뜻이라 기다릴 이유가 없다 — 호출은 한 번
    # 더 하되(샘플링이 달라지면 성공할 수 있으므로) 사용자를 3초 세워두진 않는다.
    fake_provider = _FlakyToolProvider(fail_times=0, success_text="이건 JSON이 아닙니다")
    sleeper = _SleepRecorder()
    monkeypatch.setattr(llm_engine, "provider", fake_provider)
    monkeypatch.setattr(llm_engine.asyncio, "sleep", sleeper)

    result = await process_user_message(
        user_text="테스트",
        chat_history=[],
        today_facts=[],
        date_str="2026-08-19",
    )

    assert result["response_text"] == "죄송합니다, 대화 처리 중 오류가 발생했습니다."
    assert fake_provider.calls == 2  # 재시도는 그대로 한 번 더 한다
    assert sleeper.calls == []       # 다만 대기는 없다


async def test_process_user_message_still_backs_off_on_provider_failure(monkeypatch):
    # 반대 경우: 503 같은 프로바이더 장애는 기존대로 3초 기다렸다 재시도한다.
    fake_provider = _FlakyToolProvider(
        fail_times=1,
        success_text='{"response_text": "안녕하세요!", "extracted_facts": [], "reminder_intent": null}',
    )
    sleeper = _SleepRecorder()
    monkeypatch.setattr(llm_engine, "provider", fake_provider)
    monkeypatch.setattr(llm_engine.asyncio, "sleep", sleeper)

    result = await process_user_message(
        user_text="테스트",
        chat_history=[],
        today_facts=[],
        date_str="2026-08-19",
    )

    assert result["response_text"] == "안녕하세요!"
    assert sleeper.calls == [3]


async def test_process_user_message_survives_control_characters_end_to_end(monkeypatch):
    # parse_llm_json 단위 테스트와 별개로, 유실됐던 그 경로(handle_message가 쓰는
    # 반환값)가 실제로 살아 돌아오는지까지 확인한다.
    fake_provider = _FakeProvider(
        '{"response_text": "기록했어요!\n내일도 알려주세요.", "target_date": "2026-08-19", '
        '"extracted_facts": ["저녁으로 냉라면을 먹음"], "reminder_intent": null}'
    )
    monkeypatch.setattr(llm_engine, "provider", fake_provider)

    result = await process_user_message(
        user_text="저녁으로 냉라면 먹었어",
        chat_history=[],
        today_facts=[],
        date_str="2026-08-19",
    )

    assert result["extracted_facts"] == ["저녁으로 냉라면을 먹음"]
    assert "\n" in result["response_text"]


async def test_evaluate_proactive_checkin_survives_control_characters(monkeypatch):
    fake_provider = _FakeProvider(
        '{"should_send": true, "message_to_send": "오늘 하루 어떠셨어요?\n편하게 남겨주세요."}'
    )
    monkeypatch.setattr(llm_engine, "provider", fake_provider)

    result = await evaluate_proactive_checkin(
        checkin_topic="하루 마무리 체크",
        today_facts=[],
        chat_history=[],
    )

    assert result["should_send"] is True
    assert "편하게 남겨주세요" in result["message_to_send"]


# ---------------------------------------------------------------------------
# 오늘 기록의 빈 칸 힌트 (_missing_coverage) — 능동형 체크인이 무엇을 짚을지 고르는 근거
# ---------------------------------------------------------------------------

def test_missing_coverage_only_reports_topics_whose_time_has_passed():
    # 아침 9시에 "저녁 식사가 비었다"고 알리면 당연한 소리일 뿐 아니라,
    # 그걸 근거로 말을 걸면 금지된 '미래 일정 사전 질문'이 된다.
    hint = llm_engine._missing_coverage([], datetime(2026, 9, 14, 9, 30))

    assert "기상·아침" in hint
    assert "저녁 식사" not in hint
    assert "운동" not in hint


def test_missing_coverage_lists_evening_topics_at_night():
    hint = llm_engine._missing_coverage(
        ["08:00 기상", "점심으로 김치찌개"], datetime(2026, 9, 14, 22, 30)
    )

    assert "기상·아침" not in hint  # 이미 기록됨
    assert "점심" not in hint
    assert "저녁 식사" in hint
    assert "운동" in hint
    assert "오늘의 기분·소감" in hint


def test_missing_coverage_does_not_read_technology_as_drinking():
    # "술" 한 글자를 키워드로 두면 기술/예술/수술에 걸린다. 이 사용자는 개발·AI
    # 이야기를 자주 하므로, 저녁을 안 먹은 날에도 저녁이 기록된 것으로 오판했다.
    hint = llm_engine._missing_coverage(
        ["AI 비서 토이프로젝트 기술 검토를 함"], datetime(2026, 9, 14, 22, 30)
    )

    assert "저녁 식사" in hint


def test_missing_coverage_still_counts_real_drinking_words():
    hint = llm_engine._missing_coverage(
        ["퇴근 후 팀원들과 술자리"], datetime(2026, 9, 14, 22, 30)
    )

    assert "저녁 식사" not in hint


def test_missing_coverage_counts_emotion_facts_as_covered():
    hint = llm_engine._missing_coverage(
        ["오랜만의 등산이라 개운했음"], datetime(2026, 9, 14, 23, 0)
    )

    assert "오늘의 기분·소감" not in hint
    assert "운동" not in hint  # "등산"이 운동 키워드


def test_missing_coverage_says_nothing_missing_when_all_covered():
    facts = ["07:40 기상", "점심 탕볶밥", "저녁 참치캔", "퇴근 후 운동", "뿌듯한 하루였음"]
    assert llm_engine._missing_coverage(facts, datetime(2026, 9, 14, 22, 30)) == llm_engine.NO_MISSING_TOPICS


async def test_evaluate_proactive_checkin_passes_missing_topics_into_prompt(monkeypatch):
    fake_provider = _FakeProvider('{"should_send": false, "message_to_send": ""}')
    monkeypatch.setattr(llm_engine, "provider", fake_provider)
    monkeypatch.setattr(llm_engine, "get_schedule_context", lambda: "(없음)")
    monkeypatch.setattr(
        llm_engine, "_missing_coverage", lambda facts, now: "저녁 식사, 오늘의 기분·소감"
    )

    await evaluate_proactive_checkin(checkin_topic="하루 마무리 회고", today_facts=[], chat_history=[])

    assert "저녁 식사, 오늘의 기분·소감" in fake_provider.last_prompt
    assert "하루 마무리 회고" in fake_provider.last_prompt


# ---------------------------------------------------------------------------
# 일기 프롬프트의 요일
# ---------------------------------------------------------------------------

def test_weekday_of_returns_korean_weekday():
    assert llm_engine._weekday_of("2026-09-14") == "월요일"
    assert llm_engine._weekday_of("2026-09-13") == "일요일"


def test_weekday_of_returns_empty_string_for_bad_date():
    # 프롬프트 조립은 날짜가 이상하다고 예외로 죽으면 안 된다 — 요일만 비운다.
    assert llm_engine._weekday_of("어제") == ""


async def test_generate_daily_note_includes_weekday_in_prompt(monkeypatch):
    fake_provider = _FakeProvider("# 2026-09-14 일과 기록")
    monkeypatch.setattr(llm_engine, "provider", fake_provider)

    await generate_daily_note_markdown("2026-09-14", ["점심 먹음"], [])

    assert "월요일" in fake_provider.last_prompt


# ---------------------------------------------------------------------------
# 지난 기록과의 비교 (_recent_comparable) — 체크인이 "차이"를 짚게 하는 근거
# ---------------------------------------------------------------------------

def _write_daily_note(date_str, body):
    notes_dir = os.path.join(OBSIDIAN_VAULT_PATH, "Daily Notes")
    os.makedirs(notes_dir, exist_ok=True)
    with open(os.path.join(notes_dir, f"{date_str}.md"), "w", encoding="utf-8") as f:
        f.write(body)


@pytest.fixture
def clean_daily_notes():
    notes_dir = os.path.join(OBSIDIAN_VAULT_PATH, "Daily Notes")
    if os.path.isdir(notes_dir):
        shutil.rmtree(notes_dir)
    yield
    if os.path.isdir(notes_dir):
        shutil.rmtree(notes_dir)


def test_recent_comparable_finds_previous_record_of_same_activity(clean_daily_notes):
    _write_daily_note("2026-09-03", "- 데드리프트 25회 x 7세트")
    _write_daily_note("2026-08-27", "- 데드리프트 25회 x 8세트")

    hint = llm_engine._recent_comparable(["저녁에 데드리프트 25회 x 6세트"], "2026-09-14")

    # 같은 종목의 가장 최근 기록 하나만 — 8/27이 아니라 9/3이어야 한다.
    assert "2026-09-03" in hint
    assert "2026-08-27" not in hint
    assert "7세트" in hint


def test_recent_comparable_searches_by_the_specific_keyword_that_matched_today(clean_daily_notes):
    # 오늘 fact에 "데드리프트"가 있으면 '운동' 같은 총칭이 아니라 그 종목으로 찾아야
    # "지난번보다 한 세트 줄었다"는 비교가 가능해진다.
    _write_daily_note("2026-09-09", "- 스쿼트 25회 x 6세트\n- 스탭퍼 45분")
    _write_daily_note("2026-09-07", "- 데드리프트 25회 x 8세트")

    hint = llm_engine._recent_comparable(["데드리프트 함"], "2026-09-14")

    assert "데드리프트" in hint
    assert "스쿼트" not in hint


def test_recent_comparable_skips_today_and_later_notes(clean_daily_notes):
    # 소급 갱신 중이면 오늘 이후 일기가 이미 있을 수 있는데, 그건 비교 대상이 아니다.
    _write_daily_note("2026-09-14", "- 퇴근 후 운동으로 데드리프트 7세트를 함.")
    _write_daily_note("2026-09-20", "- 퇴근 후 운동으로 스탭퍼 30분을 함.")
    _write_daily_note("2026-09-10", "- 퇴근 후 운동으로 스탭퍼 45분을 진행함.")

    hint = llm_engine._recent_comparable(["운동으로 턱걸이"], "2026-09-14")

    assert "2026-09-10" in hint
    assert "2026-09-14" not in hint
    assert "2026-09-20" not in hint


def test_recent_comparable_excludes_emotion_topic(clean_daily_notes):
    # 감정을 비교하면 "지난번엔 뿌듯하셨는데"가 되어 유도가 아니라 압박이 된다.
    _write_daily_note("2026-09-10", "- 오랜만의 등산이라 개운했음")

    hint = llm_engine._recent_comparable(["오늘은 좀 피곤했음"], "2026-09-14")

    assert hint == llm_engine.NO_COMPARABLE


def test_recent_comparable_returns_placeholder_when_nothing_to_compare(clean_daily_notes):
    _write_daily_note("2026-09-10", "- 점심 카레")

    hint = llm_engine._recent_comparable(["오늘 처음으로 볼링을 침"], "2026-09-14")

    assert hint == llm_engine.NO_COMPARABLE


def test_recent_comparable_excludes_meal_menus(clean_daily_notes):
    # 메뉴 비교("지난번엔 삶은 계란, 오늘은 그릭요거트")는 사용자에게 쓸모가 없다.
    _write_daily_note(
        "2026-09-10",
        "- 점심 식사로 카레하우스에서 믹스카츠카레를 먹음.\n- 저녁 식사로 삼겹살을 구워 먹음.",
    )

    hint = llm_engine._recent_comparable(["점심 순대국밥", "저녁 파스타"], "2026-09-14")

    assert hint == llm_engine.NO_COMPARABLE


def test_recent_comparable_caps_number_of_topics(clean_daily_notes, monkeypatch):
    monkeypatch.setattr(llm_engine, "MAX_COMPARABLE_TOPICS", 1)
    _write_daily_note(
        "2026-09-10",
        "- **07:40** 기상. 아침으로 그릭요거트를 먹고 출근.\n"
        "- 점심 식사로 카레하우스에서 믹스카츠카레를 먹음.\n"
        "- 저녁 식사로 삼겹살을 구워 먹음.\n"
        "- 퇴근 후 운동으로 스탭퍼 45분을 진행함.",
    )

    hint = llm_engine._recent_comparable(
        ["08:00 기상", "점심 순대국밥", "저녁 파스타", "운동으로 턱걸이"], "2026-09-14"
    )

    # 여러 항목이 걸려도 후보는 상한까지만 — 체크인은 어차피 하나만 골라 말한다.
    assert len(hint.splitlines()) == llm_engine.MAX_COMPARABLE_TOPICS


def test_facts_by_recent_days_includes_past_days_for_retroactive_edits(monkeypatch):
    # 소급 기록의 사각지대: 과거 날짜를 고칠 때 모델이 그 날짜에 이미 뭐가 있는지
    # 봐야 중복을 피할 수 있다. 2026-09-15에 9/14 점심을 다시 말하자 전날 저장된
    # fact가 표현만 바뀐 채 또 쌓였던 회귀.
    stored = {
        "2026-09-14": ["점심으로 소담온에서 순대국을 먹음"],
        "2026-09-12": ["청계산 등산을 다녀옴"],
    }
    monkeypatch.setattr(llm_engine, "get_today_facts", lambda d: stored.get(d, []))

    summary = llm_engine._facts_by_recent_days(["07:40 기상"], "2026-09-15")

    assert "[2026-09-15 (오늘)]" in summary
    assert "07:40 기상" in summary
    assert "[2026-09-14]" in summary and "순대국" in summary
    assert "[2026-09-12]" in summary and "청계산" in summary
    # 기록이 없는 날은 빈 칸을 만들지 않는다.
    assert "[2026-09-13]" not in summary


def test_facts_by_recent_days_survives_malformed_date(monkeypatch):
    # 프롬프트 조립 중이라 여기서 예외가 나면 사용자가 기다리는 응답이 통째로 죽는다.
    monkeypatch.setattr(llm_engine, "get_today_facts", lambda d: ["절대 안 불림"])

    summary = llm_engine._facts_by_recent_days(["오늘 fact"], "어제")

    assert "오늘 fact" in summary
    assert "절대 안 불림" not in summary


def test_recent_comparable_skips_weekend_when_today_is_weekday(clean_daily_notes):
    # 2026-09-14(월)이 오늘. 09-13은 일요일 기록이라 평일 기상 패턴과 견주면 안 되고,
    # 09-07(월)이 진짜 비교 대상이어야 한다. 실제로 주말 기록과 비교돼 "20분 일찍
    # 기상하셨다"는 오답이 나갔던 적이 있다 — 평소와 같은 평일 기상 시각이었을 뿐이다.
    _write_daily_note("2026-09-13", "- **08:00** 기상.")
    _write_daily_note("2026-09-07", "- **07:40** 기상.")

    hint = llm_engine._recent_comparable(["07:40 기상"], "2026-09-14")

    assert "2026-09-07" in hint
    assert "2026-09-13" not in hint


def test_recent_comparable_no_comparable_when_only_mismatched_day_type_exists(clean_daily_notes):
    _write_daily_note("2026-09-13", "- **08:00** 기상.")  # 일요일뿐, 평일 기록 없음

    hint = llm_engine._recent_comparable(["07:40 기상"], "2026-09-14")

    assert hint == llm_engine.NO_COMPARABLE


async def test_evaluate_proactive_checkin_passes_comparable_into_prompt(monkeypatch):
    fake_provider = _FakeProvider('{"should_send": false, "message_to_send": ""}')
    monkeypatch.setattr(llm_engine, "provider", fake_provider)
    monkeypatch.setattr(llm_engine, "get_schedule_context", lambda: "(없음)")
    monkeypatch.setattr(
        llm_engine, "_recent_comparable", lambda facts, date_str: "- 운동: 2026-09-03 일기 — 데드리프트 7세트"
    )

    await evaluate_proactive_checkin(
        checkin_topic="하루 마무리 회고", today_facts=["데드리프트 6세트"], chat_history=[]
    )

    assert "데드리프트 7세트" in fake_provider.last_prompt


async def test_evaluate_proactive_checkin_marks_total_failure(monkeypatch):
    # "보내지 않기로 판단함"과 "판단 자체를 못 함"을 호출부가 구분할 수 있어야 한다.
    monkeypatch.setattr(llm_engine, "provider", _FlakyProvider(fail_times=99, success_text="{}"))
    monkeypatch.setattr(llm_engine.asyncio, "sleep", _no_op_async_sleep)

    result = await evaluate_proactive_checkin("하루 마무리 회고", [], [])

    assert result["should_send"] is False
    assert result["failed"] is True


async def test_evaluate_proactive_checkin_does_not_mark_normal_skip_as_failure(monkeypatch):
    monkeypatch.setattr(llm_engine, "provider", _FakeProvider('{"should_send": false, "message_to_send": ""}'))
    monkeypatch.setattr(llm_engine, "get_schedule_context", lambda: "(없음)")

    result = await evaluate_proactive_checkin("점심 식사 메뉴 확인", [], [])

    assert result.get("failed") is None


# ---------------------------------------------------------------------------
# 어제 일기 주입 (_yesterday_note) — 대화 중 "달라진 점"을 짚을 근거
# ---------------------------------------------------------------------------

def test_yesterday_note_reads_previous_day(clean_daily_notes):
    _write_daily_note("2026-09-13", "# 2026-09-13 일과 기록\n- 08:00 기상")

    result = llm_engine._yesterday_note("2026-09-14")

    assert "2026-09-13" in result
    assert "08:00 기상" in result


def test_yesterday_note_handles_missing_note(clean_daily_notes):
    # 자정 합성 전이면 어제 일기가 아직 없다 — 그래도 프롬프트 조립은 계속돼야 한다.
    assert llm_engine._yesterday_note("2026-09-14") == llm_engine.YESTERDAY_NOTE_MISSING


def test_yesterday_note_handles_bad_date_string(clean_daily_notes):
    # 여기서 예외가 나면 메시지 처리 전체가 죽는다.
    assert llm_engine._yesterday_note("어제") == llm_engine.YESTERDAY_NOTE_MISSING


async def test_process_user_message_passes_yesterday_note_into_prompt(monkeypatch, clean_daily_notes):
    _write_daily_note("2026-09-13", "- 저녁으로 순대국밥")
    fake_provider = _FakeProvider('{"response_text": "네!", "extracted_facts": []}')
    monkeypatch.setattr(llm_engine, "provider", fake_provider)

    await process_user_message("오늘 저녁은 파스타야", [], [], "2026-09-14")

    assert "순대국밥" in fake_provider.last_prompt


def test_recent_comparable_skips_section_headings(clean_daily_notes):
    # 실제 볼트로 확인한 회귀: 일기에는 "## 🍱 점심" 같은 시간대 섹션 제목이 항상 있어서,
    # 거르지 않으면 내용 대신 제목이 먼저 걸려 "지난번 점심은 점심이셨네요"가 된다.
    # 09-10(목)로 둔다 — 오늘(09-14, 월)과 같은 평일이어야 평일/주말 필터에 걸리지 않는다.
    _write_daily_note(
        "2026-09-10",
        "---\ndate: 2026-09-10\n---\n\n## 🏃 운동\n- 퇴근 후 운동으로 스탭퍼 45분을 진행함.",
    )

    hint = llm_engine._recent_comparable(["운동으로 턱걸이"], "2026-09-14")

    assert "스탭퍼" in hint
    assert "🏃" not in hint


def test_is_comparable_line_rejects_headings_and_stubs():
    assert llm_engine._is_comparable_line("- 점심 식사로 어제 먹고 남은 치킨을 먹음.")
    assert not llm_engine._is_comparable_line("## 🍱 점심")
    assert not llm_engine._is_comparable_line("# 2026-09-13 일과 기록")
    assert not llm_engine._is_comparable_line("---")
    assert not llm_engine._is_comparable_line("- 점심.")


# ---------------------------------------------------------------------------
# 계산된 기념일·일정이 두 프롬프트에 실제로 들어가는지
# ---------------------------------------------------------------------------

async def test_evaluate_proactive_checkin_passes_upcoming_occasions(monkeypatch):
    fake_provider = _FakeProvider('{"should_send": false, "message_to_send": ""}')
    monkeypatch.setattr(llm_engine, "provider", fake_provider)
    monkeypatch.setattr(llm_engine, "get_schedule_context", lambda: "(없음)")
    monkeypatch.setattr(
        llm_engine, "get_upcoming_occasions",
        lambda today=None: "- 내일 (2026-09-08 화): [[오순영]](어머니) 생일",
    )

    await evaluate_proactive_checkin("하루 마무리 회고", [], [])

    assert "어머니) 생일" in fake_provider.last_prompt


async def test_process_user_message_passes_upcoming_occasions(monkeypatch, clean_daily_notes):
    # 실제 사고는 대화 경로에서 났다 — 사용자가 "어머니 생신이 언제야?"라고 물었고
    # 봇이 음력을 직접 환산해 틀렸다. 그래서 이쪽 프롬프트에도 계산된 값이 들어가야 한다.
    fake_provider = _FakeProvider('{"response_text": "네!", "extracted_facts": []}')
    monkeypatch.setattr(llm_engine, "provider", fake_provider)
    monkeypatch.setattr(
        llm_engine, "get_upcoming_occasions",
        lambda today=None: "- D-5 (2026-09-08 화): [[오순영]](어머니) 생일",
    )

    await process_user_message("어머니 생신이 언제야?", [], [], "2026-09-03")

    assert "2026-09-08" in fake_provider.last_prompt


async def test_daily_note_falls_back_when_claude_cli_reports_error_with_exit_zero(monkeypatch):
    # claude -p는 429(사용량 한도)에도 exit 0으로 끝나고 오류 문장을 result에 담는다.
    # 그 문장이 is_fallback=False 일기로 돌아오면 save_daily_note_if_not_downgrade가
    # 막지 못하고 멀쩡한 기존 일기를 덮어쓴다 — 반드시 폴백이어야 한다.
    import json
    import subprocess
    from app import llm_providers

    def fake_run(cmd, **kwargs):
        out = json.dumps({"type": "result", "subtype": "success", "is_error": True,
                          "api_error_status": 429, "result": "You've hit your session limit"})
        return subprocess.CompletedProcess(cmd, 0, out, "")

    monkeypatch.setattr(llm_providers.subprocess, "run", fake_run)
    cli_provider = llm_providers.ClaudeCliProvider.__new__(llm_providers.ClaudeCliProvider)
    cli_provider._cli_path = "/fake/claude"
    monkeypatch.setattr(llm_engine, "provider", cli_provider)
    monkeypatch.setattr(llm_engine.asyncio, "sleep", _no_op_async_sleep)

    result = await generate_daily_note_markdown("2026-08-19", ["사실1"], [])

    assert result.is_fallback is True
    assert "session limit" not in result.markdown


def test_needs_lookup_skips_only_short_acknowledgements():
    assert not llm_engine.needs_lookup("ㅇㅇ")
    assert not llm_engine.needs_lookup("내가 말한거 알아들었어?")
    assert llm_engine.needs_lookup("요즘 운동 얼마나 했더라? 휴가 끝나면 다시 시작해야지")


async def test_process_user_message_requires_a_lookup_for_real_messages(monkeypatch):
    seen = {}

    class _Provider:
        available = True

        def generate_with_tools(self, prompt, tools, tool_executor, max_rounds=3, require_tool=False):
            seen["require_tool"], seen["max_rounds"] = require_tool, max_rounds
            return '{"response_text": "ok", "extracted_facts": [], "reminder_intent": null}'

    monkeypatch.setattr(llm_engine, "provider", _Provider())
    await llm_engine.process_user_message("오늘 턱걸이 5회씩 8세트 했어", [], [], "2026-11-17")
    assert seen == {"require_tool": True, "max_rounds": llm_engine.PROCESS_MESSAGE_MAX_ROUNDS}
    await llm_engine.process_user_message("고마워", [], [], "2026-11-17")
    assert seen["require_tool"] is False
