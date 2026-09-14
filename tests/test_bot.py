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
import re
import pytest
from freezegun import freeze_time
from telegram.error import Conflict, NetworkError

from app import bot
from app import config
from app import scheduler
from app import telegram_utils
from app.database import get_today_facts, get_due_reminders, save_today_fact
from app.obsidian_writer import DailyNote, read_daily_note, save_daily_note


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
    def __init__(self, args=None):
        self.application = None
        self.error = None
        self.args = args or []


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
    # 예외가 handle_message 밖으로 새어나가면 안 되고(guarded가 잡는다), 사용자는
    # 침묵 대신 실패했다는 안내를 받아야 한다.
    with freeze_time("2026-08-19 09:00:00"):
        await bot.handle_message(update, _FakeContext())

    update.message.reply_text.assert_awaited()
    assert update.message.reply_text.call_args.args[0] == bot.USER_FACING_ERROR


async def test_reply_safely_forwards_to_message_reply_text():
    # 청크 분할/파싱 실패 폴백/네트워크 재시도 자체는 telegram_utils.send_long_message가
    # 책임지고 tests/test_telegram_utils.py가 검증한다. 여기선 reply_safely가 그
    # 헬퍼에 message.reply_text를 올바른 시그니처로 연결해주는지만 확인한다.
    message = _FakeMessage("dummy")

    await bot.reply_safely(message, "안녕하세요")

    message.reply_text.assert_awaited_once_with("안녕하세요", parse_mode="Markdown")


async def test_markdown_texts_have_balanced_underscores():
    # 텔레그램 legacy Markdown에서 `_`는 이탤릭 시작이라 짝이 안 맞으면 메시지 전체가
    # BadRequest로 거부된다. 2026-09-15 09:13:42 /help가 `/cancel_reminder`의 밑줄
    # 하나 때문에 그렇게 죽었다. Markdown으로 보내는 문구만 대상이다.
    for name, text in (("WELCOME_TEXT", bot.WELCOME_TEXT), ("HELP_TEXT", bot.HELP_TEXT)):
        unescaped = len(re.findall(r"(?<!\\)_", text))
        assert unescaped % 2 == 0, f"{name}에 이스케이프되지 않은 `_`가 홀수 개 ({unescaped})"
        assert text.count("**") % 2 == 0, f"{name}의 `**` 짝이 맞지 않음"


async def test_help_and_start_go_through_reply_safely(monkeypatch):
    # 이 두 핸들러는 reply_text를 직접 불러서 파싱 실패 시 평문 재전송 폴백을 못 탔다.
    monkeypatch.setattr(bot, "ALLOWED_TELEGRAM_USER_ID", "")
    sent = []
    monkeypatch.setattr(bot, "reply_safely", AsyncMock(side_effect=lambda m, t, **k: sent.append(t)))
    monkeypatch.setattr(bot, "set_target_chat_id", lambda _: None)

    await bot.help_command(_FakeUpdate("/help"), _FakeContext())
    await bot.start_command(_FakeUpdate("/start"), _FakeContext())

    assert sent == [bot.HELP_TEXT, bot.WELCOME_TEXT]


async def test_reply_safely_retries_after_network_error_then_succeeds(monkeypatch):
    monkeypatch.setattr(telegram_utils.asyncio, "sleep", AsyncMock())  # 재시도 대기시간 실제로 기다리지 않음
    message = _FakeMessage("dummy")
    message.reply_text = AsyncMock(side_effect=[NetworkError("연결 끊김"), None])

    await bot.reply_safely(message, "안녕하세요")

    assert message.reply_text.await_count == 2


async def test_make_daily_note_command_sends_full_content_without_truncating(monkeypatch):
    # 예전엔 4000자 넘으면 [:3900]+"..."로 뒷부분을 잘라 버렸다 — reply_safely로
    # 바뀐 뒤에는 내용 손실 없이 여러 메시지로 나눠 보내는지 확인한다.
    monkeypatch.setattr(bot, "ALLOWED_TELEGRAM_USER_ID", "")

    long_content = "가" * 5000  # 4000자 안전 기준을 넘기는 긴 일기 내용

    async def fake_generate(date_str, today_facts, chat_logs):
        return DailyNote(long_content, is_fallback=False)

    monkeypatch.setattr(bot, "generate_daily_note_markdown", fake_generate)

    update = _FakeUpdate("/make_daily_note")
    with freeze_time("2026-08-19 23:59:00"):
        await bot.make_daily_note_command(update, _FakeContext())

    all_sent_text = "".join(call.args[0] for call in update.message.reply_text.call_args_list)
    assert long_content in all_sent_text  # 어디에도 잘리지 않고 전부 전달됨


# --- 핸들러 실패를 사용자에게 알리기 ------------------------------------------
# notify_error는 NOTIFY_ERRORS_TO_TELEGRAM이 꺼져 있으면(기본값) 로그만 남긴다.
# 그것만 믿던 시절엔 사용자가 메시지를 보내고 아무 응답도 못 받았다
# (2026-09-04 20:26 "Handle message error: httpx.ConnectError").


async def test_command_failure_tells_the_user_even_with_notifications_off(monkeypatch):
    monkeypatch.setattr(bot, "ALLOWED_TELEGRAM_USER_ID", "")
    monkeypatch.setattr(config, "NOTIFY_ERRORS_TO_TELEGRAM", False, raising=False)

    def boom(date_str):
        raise RuntimeError("DB 폭발")

    monkeypatch.setattr(bot, "get_today_facts", boom)

    update = _FakeUpdate("/summary")
    await bot.summary_command(update, _FakeContext())

    assert update.message.reply_text.call_args.args[0] == bot.USER_FACING_ERROR
    assert update.message.reply_text.call_args.kwargs["parse_mode"] is None


async def test_apology_failure_does_not_escape(monkeypatch):
    # 애초에 전송이 안 돼서 실패한 경우엔 사과도 실패한다. 그 예외가 guarded 밖으로
    # 새어나가면 PTB의 global_error_handler까지 올라가므로 반드시 삼켜야 한다.
    monkeypatch.setattr(bot, "ALLOWED_TELEGRAM_USER_ID", "")
    monkeypatch.setattr(telegram_utils.asyncio, "sleep", AsyncMock())

    async def fake_process(*args, **kwargs):
        raise RuntimeError("provider 폭발")

    monkeypatch.setattr(bot, "process_user_message", fake_process)

    update = _FakeUpdate("아무 말")
    update.message.reply_text = AsyncMock(side_effect=NetworkError("연결 끊김"))

    with freeze_time("2026-08-19 09:00:00"):
        await bot.handle_message(update, _FakeContext())  # 예외가 나면 테스트 실패


async def test_update_without_message_is_not_apologized_to(monkeypatch):
    # 편집된 메시지나 채널 포스트처럼 update.message가 없는 업데이트도 있다.
    monkeypatch.setattr(bot, "ALLOWED_TELEGRAM_USER_ID", "")

    update = _FakeUpdate("아무 말")
    update.message = None

    await bot.apologize_safely(update)  # AttributeError 없이 조용히 끝나야 한다


async def test_polling_conflict_is_logged_but_not_reported_to_user(monkeypatch):
    # Conflict는 2026-08-27~09-12에 5번 났고 매번 봇이 그대로 살아남아 이후 메시지를
    # 정상 처리했다. 사용자가 할 수 있는 일이 없으므로 알리지 않는다.
    notified = []
    monkeypatch.setattr(bot, "notify_error", AsyncMock(side_effect=lambda *a: notified.append(a)))

    context = _FakeContext()
    context.error = Conflict("terminated by other getUpdates request")

    await bot.global_error_handler(_FakeUpdate("아무 말"), context)

    assert notified == []


async def test_unexpected_polling_error_still_reports(monkeypatch):
    notified = []

    async def fake_notify(*args):
        notified.append(args)

    monkeypatch.setattr(bot, "notify_error", fake_notify)

    context = _FakeContext()
    context.error = RuntimeError("예상 못 한 것")

    await bot.global_error_handler(_FakeUpdate("아무 말"), context)

    assert len(notified) == 1


# --- 텍스트가 아닌 메시지 / 모르는 명령어 --------------------------------------
# 예전엔 핸들러가 `filters.TEXT & ~filters.COMMAND` 하나뿐이라 사진·음성·스티커와
# 오타 명령어가 저장도 응답도 없이 사라졌다 — 사용자에겐 봇이 죽은 것과 똑같이 보인다.


class _FakeAttachmentMessage(_FakeMessage):
    def __init__(self, caption=None, **attachments):
        super().__init__(text=None)
        self.caption = caption
        for name, value in attachments.items():
            setattr(self, name, value)


class _FakeAttachmentUpdate(_FakeUpdate):
    def __init__(self, caption=None, user_id=111, chat_id=222, **attachments):
        super().__init__(text=None, user_id=user_id, chat_id=chat_id)
        self.message = _FakeAttachmentMessage(caption=caption, **attachments)


async def test_photo_with_caption_is_processed_like_a_normal_message(monkeypatch):
    # 사진 + "오늘 점심 탕볶밥" 캡션이 통째로 버려지던 게 제일 아까웠다. 캡션은
    # 사용자가 직접 쓴 문장이므로 일반 메시지와 똑같은 경로를 타야 한다.
    monkeypatch.setattr(bot, "ALLOWED_TELEGRAM_USER_ID", "")
    seen = {}

    async def fake_process(user_text, history, facts, date_str):
        seen["text"] = user_text
        return {"response_text": "기록했습니다", "target_date": date_str,
                "extracted_facts": ["점심으로 탕볶밥"], "reminder_intent": None}

    monkeypatch.setattr(bot, "process_user_message", fake_process)

    update = _FakeAttachmentUpdate(caption="오늘 점심 탕볶밥", photo=["file_id"])
    with freeze_time("2026-08-19 12:40:00"):
        await bot.handle_non_text_message(update, _FakeContext())

    # 캡션은 그대로 넘어가야 한다 — "[사진]" 같은 꼬리표를 붙이면 raw/를 거쳐
    # 위키에 그 꼬리표까지 적힌다.
    assert seen["text"] == "오늘 점심 탕볶밥"
    assert "점심으로 탕볶밥" in get_today_facts("2026-08-19")


async def test_attachment_without_caption_is_answered_but_not_recorded(monkeypatch):
    # "사진 1장 받음" 같은 자리표시자를 raw/에 남기면 위키 compile이 그걸 그날의
    # 일과로 적어 넣는다. 내용 없는 기록은 일기에 도움이 안 되므로 남기지 않는다.
    monkeypatch.setattr(bot, "ALLOWED_TELEGRAM_USER_ID", "")
    saved_raw = []
    monkeypatch.setattr(bot, "save_raw_chat_log", lambda *a: saved_raw.append(a))

    update = _FakeAttachmentUpdate(voice=object())
    await bot.handle_non_text_message(update, _FakeContext())

    reply = update.message.reply_text.call_args.args[0]
    assert "음성 메시지" in reply
    assert saved_raw == []


async def test_attachment_kind_is_named_specifically():
    assert bot.describe_attachment(_FakeAttachmentMessage(voice=object())) == "음성 메시지"
    assert bot.describe_attachment(_FakeAttachmentMessage(sticker=object())) == "스티커"
    assert bot.describe_attachment(_FakeAttachmentMessage(document=object())) == "파일"
    assert bot.describe_attachment(_FakeAttachmentMessage()) == "이 형식의 메시지"


async def test_unknown_command_lists_the_real_ones(monkeypatch):
    monkeypatch.setattr(bot, "ALLOWED_TELEGRAM_USER_ID", "")

    update = _FakeUpdate("/sumary")
    await bot.unknown_command(update, _FakeContext())

    reply = update.message.reply_text.call_args.args[0]
    assert "/summary" in reply and "/make_daily_note" in reply and "/help" in reply


def test_unknown_command_handler_is_registered_after_the_real_commands(monkeypatch):
    # PTB는 같은 group에서 처음 매칭된 핸들러 하나만 실행한다. 이 순서가 뒤집히면
    # /help까지 "모르는 명령어"가 되어버린다.
    monkeypatch.setattr(bot, "TELEGRAM_BOT_TOKEN", "123:fake-token-for-builder")
    app = bot.build_bot_app()
    callbacks = [h.callback for h in app.handlers[0]]

    assert callbacks.index(bot.help_command) < callbacks.index(bot.unknown_command)
    assert callbacks.index(bot.make_daily_note_command) < callbacks.index(bot.unknown_command)
    assert callbacks.index(bot.handle_message) < callbacks.index(bot.handle_non_text_message)


def test_each_message_kind_matches_exactly_one_handler():
    """
    `~filters.COMMAND & ~filters.TEXT & ~filters.StatusUpdate.ALL`은 조용히 과·소
    매칭되기 쉬운 조합이라(빠뜨리면 메시지가 사라지고, 넘치면 텍스트를 가로챈다)
    실제 telegram.Message 객체로 라우팅을 고정해둔다.
    """
    from datetime import datetime as _dt

    from telegram import Chat, Message, MessageEntity, PhotoSize, Sticker, Update, User, Voice
    from telegram.ext import filters

    chat, user = Chat(id=1, type="private"), User(id=1, is_bot=False, first_name="t")

    def _upd(**kwargs):
        msg = Message(message_id=1, date=_dt.now(), chat=chat, from_user=user, **kwargs)
        return Update(update_id=1, message=msg)

    photo = [PhotoSize(file_id="a", file_unique_id="a", width=1, height=1)]
    cases = {
        "text": (_upd(text="안녕"), "text"),
        "command": (_upd(text="/help", entities=[MessageEntity(type="bot_command", offset=0, length=5)]), "command"),
        "photo": (_upd(photo=photo), "other"),
        "photo_with_caption": (_upd(photo=photo, caption="점심"), "other"),
        "voice": (_upd(voice=Voice(file_id="v", file_unique_id="v", duration=3)), "other"),
        "sticker": (_upd(sticker=Sticker(file_id="s", file_unique_id="s", width=1, height=1,
                                         is_animated=False, is_video=False, type="regular")), "other"),
        "status_update": (_upd(new_chat_members=[user]), "none"),
    }
    matchers = {
        "text": filters.TEXT & ~filters.COMMAND,
        "command": filters.COMMAND,
        "other": ~filters.COMMAND & ~filters.TEXT & ~filters.StatusUpdate.ALL,
    }

    for name, (update, expected) in cases.items():
        matched = [key for key, f in matchers.items() if f.check_update(update)]
        assert matched == ([expected] if expected != "none" else []), f"{name}: {matched}"


# --- 알림 조회/취소 -----------------------------------------------------------
# 예약만 되고 조회·취소할 방법이 전혀 없었다. 실제로 8/24에 잡힌 9/15 알림이 DB에만
# 남아 있었고 사용자는 그게 있는지조차 알 수 없었다.


async def test_reminders_command_says_so_when_empty(monkeypatch):
    monkeypatch.setattr(bot, "ALLOWED_TELEGRAM_USER_ID", "")
    monkeypatch.setattr(bot, "get_pending_reminders", lambda: [])

    update = _FakeUpdate("/reminders")
    await bot.reminders_command(update, _FakeContext())

    assert "예약된 알림이 없습니다" in update.message.reply_text.call_args.args[0]


async def test_reminders_command_lists_id_time_and_content(monkeypatch):
    monkeypatch.setattr(bot, "ALLOWED_TELEGRAM_USER_ID", "")
    monkeypatch.setattr(bot, "get_pending_reminders", lambda: [
        {"id": 5, "target_time": "2026-09-15 09:00:00", "content": "Claude 플랜 취소하기"},
    ])

    update = _FakeUpdate("/reminders")
    await bot.reminders_command(update, _FakeContext())

    reply = update.message.reply_text.call_args.args[0]
    assert "5." in reply and "2026-09-15 09:00:00" in reply and "Claude 플랜 취소하기" in reply
    assert "/cancel_reminder" in reply  # 목록만 보여주고 취소법을 안 알려주면 반쪽이다


@pytest.mark.parametrize("args", [[], ["abc"], ["1", "2"]])
async def test_cancel_reminder_command_explains_usage_for_bad_args(monkeypatch, args):
    monkeypatch.setattr(bot, "ALLOWED_TELEGRAM_USER_ID", "")
    cancelled = []
    monkeypatch.setattr(bot, "cancel_reminder", lambda rid: cancelled.append(rid))

    update = _FakeUpdate("/cancel_reminder")
    await bot.cancel_reminder_command(update, _FakeContext(args=args))

    assert "사용법" in update.message.reply_text.call_args.args[0]
    assert cancelled == []


async def test_cancel_reminder_command_reports_unknown_number(monkeypatch):
    monkeypatch.setattr(bot, "ALLOWED_TELEGRAM_USER_ID", "")
    monkeypatch.setattr(bot, "cancel_reminder", lambda rid: None)

    update = _FakeUpdate("/cancel_reminder")
    await bot.cancel_reminder_command(update, _FakeContext(args=["42"]))

    assert "찾지 못했습니다" in update.message.reply_text.call_args.args[0]


async def test_cancel_reminder_command_echoes_what_it_cancelled(monkeypatch):
    # 번호를 잘못 눌렀을 때 바로 알아채야 한다.
    monkeypatch.setattr(bot, "ALLOWED_TELEGRAM_USER_ID", "")
    monkeypatch.setattr(bot, "cancel_reminder", lambda rid: {
        "id": rid, "target_time": "2026-09-15 09:00:00", "content": "Claude 플랜 취소하기"})

    update = _FakeUpdate("/cancel_reminder")
    await bot.cancel_reminder_command(update, _FakeContext(args=["5"]))

    reply = update.message.reply_text.call_args.args[0]
    assert "취소했습니다" in reply and "Claude 플랜 취소하기" in reply


async def test_unparseable_reminder_time_is_reported_instead_of_silently_stored(monkeypatch):
    # 예전엔 LLM이 준 값을 그대로 저장했고, 형식이 아니면 영원히 울리지 않는 알림이
    # 되면서 사용자에겐 "예약되었습니다"라고 답했다.
    monkeypatch.setattr(bot, "ALLOWED_TELEGRAM_USER_ID", "")

    async def fake_process(user_text, history, facts, date_str):
        return {"response_text": "네!", "target_date": date_str, "extracted_facts": [],
                "reminder_intent": {"target_time": "내일 15시", "content": "미팅"}}

    monkeypatch.setattr(bot, "process_user_message", fake_process)

    update = _FakeUpdate("내일 3시에 미팅 알림해줘")
    with freeze_time("2026-08-19 09:00:00"):
        await bot.handle_message(update, _FakeContext())

    reply = update.message.reply_text.call_args.args[0]
    assert "예약하지 못했습니다" in reply
    assert get_due_reminders("2099-01-01 00:00:00") == []


async def test_scheduled_reminder_reply_includes_its_cancel_command(monkeypatch):
    monkeypatch.setattr(bot, "ALLOWED_TELEGRAM_USER_ID", "")

    async def fake_process(user_text, history, facts, date_str):
        return {"response_text": "네!", "target_date": date_str, "extracted_facts": [],
                "reminder_intent": {"target_time": "2026-08-20T15:00:00", "content": "미팅"}}

    monkeypatch.setattr(bot, "process_user_message", fake_process)

    update = _FakeUpdate("내일 3시에 미팅 알림해줘")
    with freeze_time("2026-08-19 09:00:00"):
        await bot.handle_message(update, _FakeContext())

    assert "/cancel_reminder" in update.message.reply_text.call_args.args[0]


async def test_retroactive_update_keeps_the_old_note_when_synthesis_falls_back(monkeypatch):
    """
    2026-08-24 20:30에 실제로 일어난 일의 재현: 사용자가 어제 일을 추가로 말했고,
    fact는 저장됐지만 일기 재합성이 429로 세 번 다 실패해 폴백이 나왔다. 예전 코드는
    그 폴백으로 전날 자정에 정상 합성된 일기를 덮어썼다.
    """
    monkeypatch.setattr(bot, "ALLOWED_TELEGRAM_USER_ID", "")
    good_note = "---\ndate: 2026-08-18\n---\n\n# 2026-08-18 일과 기록\n\n## 🌅 오전\n- **09:30 기상**"
    save_daily_note("2026-08-18", good_note)

    async def fake_process(user_text, history, facts, date_str):
        return {"response_text": "기록했습니다", "target_date": "2026-08-18",
                "extracted_facts": ["저녁 식사 후 스탭퍼를 50분 탔음"], "reminder_intent": None}

    async def fake_generate(date_str, today_facts, chat_logs):
        return DailyNote(f"# {date_str} 일과 기록\n\n## 수집된 정보\n- 폴백", is_fallback=True)

    monkeypatch.setattr(bot, "process_user_message", fake_process)
    monkeypatch.setattr(bot, "generate_daily_note_markdown", fake_generate)

    update = _FakeUpdate("어제 저녁에 스탭퍼 50분 탔어")
    with freeze_time("2026-08-19 20:30:00"):
        await bot.handle_message(update, _FakeContext())

    assert read_daily_note("2026-08-18") == good_note          # 일기는 그대로
    assert "저녁 식사 후 스탭퍼를 50분 탔음" in get_today_facts("2026-08-18")  # fact는 저장됨
    assert "그대로 두었습니다" in update.message.reply_text.call_args.args[0]


async def test_make_daily_note_keeps_the_old_note_when_synthesis_falls_back(monkeypatch):
    # 같은 구조: 이미 만든 오늘 일기가 있는데 다시 돌렸다가 503이 나는 경우.
    monkeypatch.setattr(bot, "ALLOWED_TELEGRAM_USER_ID", "")
    good_note = "# 2026-08-19 일과 기록\n\n## 🌅 오전\n- **07:40 기상**"
    save_daily_note("2026-08-19", good_note)

    async def fake_generate(date_str, today_facts, chat_logs):
        return DailyNote("# 폴백", is_fallback=True)

    monkeypatch.setattr(bot, "generate_daily_note_markdown", fake_generate)

    update = _FakeUpdate("/make_daily_note")
    with freeze_time("2026-08-19 23:59:00"):
        await bot.make_daily_note_command(update, _FakeContext())

    assert read_daily_note("2026-08-19") == good_note
    assert "기존 일기를 그대로 두었습니다" in update.message.reply_text.call_args.args[0]
