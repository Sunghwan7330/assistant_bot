"""
bot.py의 handle_message — 대화 한 턴을 받아서 사실 추출/저장, 소급 일기
업데이트, 리마인더 예약, 응답까지 이어지는 메인 핸들러.

process_user_message만 가짜로 바꿔서 "LLM이 이렇게 답했다"를 통제하고,
그 외 database/obsidian_writer는 conftest가 격리해둔 실제 경로로 그대로
동작시킨다 — 어차피 그 함수들은 별도 테스트로 이미 검증돼 있으므로, 여기서는
handle_message가 그 결과들을 올바르게 엮어내는지에 집중한다.
"""
from unittest.mock import AsyncMock

import os
import pytest
from freezegun import freeze_time
from telegram.error import BadRequest, NetworkError

import bot
import config
import scheduler
from database import get_today_facts, get_due_reminders, save_today_fact


@pytest.fixture(autouse=True)
def _restore_target_chat_id():
    """handle_message는 매번 scheduler.set_target_chat_id()를 호출해서 전역
    상태를 바꾼다. 다른 테스트 파일(test_scheduler.py)이 그 값에 의존하므로
    테스트가 끝나면 원래대로 복구해둔다."""
    original = scheduler.get_target_chat_id()
    yield
    scheduler.set_target_chat_id(original)


class _FakeMessage:
    def __init__(self, text):
        self.text = text
        self.reply_text = AsyncMock()


class _FakeChat:
    def __init__(self, chat_id):
        self.id = chat_id


class _FakeUser:
    def __init__(self, user_id):
        self.id = user_id


class _FakeUpdate:
    def __init__(self, text, user_id=111, chat_id=222):
        self.message = _FakeMessage(text)
        self.effective_user = _FakeUser(user_id)
        self.effective_chat = _FakeChat(chat_id)


class _FakeContext:
    def __init__(self):
        self.application = None


async def test_handle_message_saves_new_fact_and_replies(monkeypatch):
    monkeypatch.setattr(bot, "ALLOWED_TELEGRAM_USER_ID", "")  # 아무나 허용

    async def fake_process(user_text, chat_history, today_facts, date_str):
        return {
            "response_text": "잘 기록했어요!",
            "target_date": date_str,
            "extracted_facts": ["아침 산책함"],
            "reminder_intent": None,
        }

    monkeypatch.setattr(bot, "process_user_message", fake_process)

    update = _FakeUpdate("오늘 아침에 산책했어")
    with freeze_time("2026-08-19 09:00:00"):
        await bot.handle_message(update, _FakeContext())

    assert get_today_facts("2026-08-19") == ["아침 산책함"]
    update.message.reply_text.assert_awaited_once()
    args, _ = update.message.reply_text.call_args
    assert args[0] == "잘 기록했어요!"


async def test_handle_message_does_not_duplicate_already_known_fact(monkeypatch):
    monkeypatch.setattr(bot, "ALLOWED_TELEGRAM_USER_ID", "")

    async def fake_process(user_text, chat_history, today_facts, date_str):
        # LLM이 이미 알고 있는 사실을 그대로 다시 돌려주는 상황을 흉내낸다.
        return {
            "response_text": "네",
            "target_date": date_str,
            "extracted_facts": today_facts,
            "reminder_intent": None,
        }

    monkeypatch.setattr(bot, "process_user_message", fake_process)

    with freeze_time("2026-08-19 09:00:00"):
        save_today_fact("2026-08-19", "기존 사실")
        await bot.handle_message(_FakeUpdate("아무 말"), _FakeContext())

    assert get_today_facts("2026-08-19") == ["기존 사실"]  # 중복 저장 안 됨


async def test_handle_message_updates_past_daily_note_retroactively(monkeypatch):
    monkeypatch.setattr(bot, "ALLOWED_TELEGRAM_USER_ID", "")

    async def fake_process(user_text, chat_history, today_facts, date_str):
        return {
            "response_text": "기록했어요",
            "target_date": "2026-08-10",
            "extracted_facts": ["제주도 여행함"],
            "reminder_intent": None,
        }

    monkeypatch.setattr(bot, "process_user_message", fake_process)

    update = _FakeUpdate("8월 10일에 제주도 갔다옴")
    with freeze_time("2026-08-19 09:00:00"):
        await bot.handle_message(update, _FakeContext())

    assert get_today_facts("2026-08-10") == ["제주도 여행함"]

    # generate_daily_note_markdown은 목킹하지 않고 실제(no-provider 폴백)로 돌려서
    # bot -> llm_engine -> obsidian_writer 연동까지 같이 확인한다.
    past_note_path = os.path.join(config.OBSIDIAN_VAULT_PATH, "Daily Notes", "2026-08-10.md")
    with open(past_note_path, "r", encoding="utf-8") as f:
        content = f.read()
    assert "제주도 여행함" in content

    args, _ = update.message.reply_text.call_args
    assert "과거 일기 업데이트" in args[0]


async def test_handle_message_schedules_reminder(monkeypatch):
    monkeypatch.setattr(bot, "ALLOWED_TELEGRAM_USER_ID", "")

    async def fake_process(user_text, chat_history, today_facts, date_str):
        return {
            "response_text": "알겠습니다",
            "target_date": date_str,
            "extracted_facts": [],
            "reminder_intent": {"target_time": "2026-08-19T15:00:00", "content": "약 먹기"},
        }

    monkeypatch.setattr(bot, "process_user_message", fake_process)

    update = _FakeUpdate("오후 3시에 약 먹으라고 알려줘")
    with freeze_time("2026-08-19 09:00:00"):
        await bot.handle_message(update, _FakeContext())

    due = get_due_reminders("2026-08-19 15:00:00")
    assert any(r["content"] == "약 먹기" for r in due)

    args, _ = update.message.reply_text.call_args
    assert "알림이 예약되었습니다" in args[0]


async def test_handle_message_ignores_disallowed_user(monkeypatch):
    monkeypatch.setattr(bot, "ALLOWED_TELEGRAM_USER_ID", "999999")

    called = False

    async def fake_process(*args, **kwargs):
        nonlocal called
        called = True
        return {}

    monkeypatch.setattr(bot, "process_user_message", fake_process)

    update = _FakeUpdate("아무 말", user_id=111)  # 999999와 다름
    with freeze_time("2026-08-19 09:00:00"):
        await bot.handle_message(update, _FakeContext())

    assert called is False
    update.message.reply_text.assert_not_awaited()
    assert get_today_facts("2026-08-19") == []


async def test_handle_message_recovers_from_processing_exception(monkeypatch):
    monkeypatch.setattr(bot, "ALLOWED_TELEGRAM_USER_ID", "")

    async def fake_process(*args, **kwargs):
        raise RuntimeError("provider 폭발")

    monkeypatch.setattr(bot, "process_user_message", fake_process)

    update = _FakeUpdate("아무 말")
    # 예외가 handle_message 밖으로 새어나가면 안 된다 (notify_error가 잡아서 처리).
    with freeze_time("2026-08-19 09:00:00"):
        await bot.handle_message(update, _FakeContext())

    update.message.reply_text.assert_not_awaited()


async def test_reply_safely_retries_after_network_error_then_succeeds(monkeypatch):
    monkeypatch.setattr(bot.asyncio, "sleep", AsyncMock())  # 재시도 대기시간 실제로 기다리지 않음
    message = _FakeMessage("dummy")
    message.reply_text = AsyncMock(side_effect=[NetworkError("연결 끊김"), None])

    await bot.reply_safely(message, "안녕하세요")

    assert message.reply_text.await_count == 2


async def test_reply_safely_raises_after_exhausting_retries(monkeypatch):
    monkeypatch.setattr(bot.asyncio, "sleep", AsyncMock())
    message = _FakeMessage("dummy")
    message.reply_text = AsyncMock(side_effect=NetworkError("연결 끊김"))

    with pytest.raises(NetworkError):
        await bot.reply_safely(message, "안녕하세요")

    # 최초 시도 + REPLY_NETWORK_RETRIES회 재시도 모두 소진했는지 확인
    assert message.reply_text.await_count == bot.REPLY_NETWORK_RETRIES + 1


async def test_reply_safely_falls_back_to_plain_text_on_markdown_parse_failure():
    message = _FakeMessage("dummy")
    message.reply_text = AsyncMock(side_effect=[BadRequest("파싱 실패"), None])

    await bot.reply_safely(message, "안녕*하세요")

    assert message.reply_text.await_count == 2
