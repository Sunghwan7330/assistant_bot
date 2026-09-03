"""
target_chat_id 기본값 로직 회귀 테스트. 재기동 직후 target_chat_id가 None으로
남아있어서 능동형 알림/자정 일기 전송이 스킵되던 실제 프로덕션 버그
(scheduler.py의 _default_target_chat_id 도입 배경)를 다시 잡아내기 위함.
"""
from types import SimpleNamespace
from unittest.mock import AsyncMock

from freezegun import freeze_time

import scheduler
from database import save_today_fact


def test_default_target_chat_id_parses_valid_numeric_id(monkeypatch):
    monkeypatch.setattr(scheduler, "ALLOWED_TELEGRAM_USER_ID", "681097799")
    assert scheduler._default_target_chat_id() == 681097799


def test_default_target_chat_id_returns_none_when_unset(monkeypatch):
    monkeypatch.setattr(scheduler, "ALLOWED_TELEGRAM_USER_ID", "")
    assert scheduler._default_target_chat_id() is None


def test_default_target_chat_id_returns_none_for_non_numeric_value(monkeypatch):
    monkeypatch.setattr(scheduler, "ALLOWED_TELEGRAM_USER_ID", "not-a-number")
    assert scheduler._default_target_chat_id() is None


def test_module_level_target_chat_id_set_at_import_time():
    # conftest.py가 import 전에 ALLOWED_TELEGRAM_USER_ID="12345"를 세팅해두므로,
    # 재시작 직후(=이 모듈이 막 import된 시점)에도 target_chat_id가 이미
    # 채워져 있어야 한다 — 이게 바로 그 버그가 고쳐졌는지 보는 핵심 단언.
    assert scheduler.target_chat_id == 12345


def test_set_and_get_target_chat_id_roundtrip():
    original = scheduler.get_target_chat_id()
    try:
        scheduler.set_target_chat_id(999)
        assert scheduler.get_target_chat_id() == 999
    finally:
        scheduler.set_target_chat_id(original)


async def test_midnight_job_sends_full_note_without_truncating_or_markdown(monkeypatch):
    # 예전엔 4000자 넘으면 [:3900]+"..."로 뒷부분을 잘라 버렸다 — send_long_message로
    # 바꾼 뒤에는 내용 손실 없이 나눠 보내되, 자정 일기는 의도적으로 계속 평문
    # (parse_mode=None)이어야 한다.
    save_today_fact("2026-08-18", "테스트 사실")  # today_facts/chat_logs 둘 다 비어있으면 스킵되므로

    long_note = "가" * 5000

    async def fake_generate(date_str, today_facts, chat_logs):
        return long_note

    monkeypatch.setattr(scheduler, "generate_daily_note_markdown", fake_generate)
    monkeypatch.setattr(scheduler, "save_daily_note", lambda date_str, content: f"/fake/{date_str}.md")

    fake_bot = AsyncMock()
    monkeypatch.setattr(scheduler, "telegram_app", SimpleNamespace(bot=fake_bot))
    monkeypatch.setattr(scheduler, "target_chat_id", 999)

    with freeze_time("2026-08-19 00:00:05"):
        await scheduler.run_midnight_daily_note_job()

    all_sent = "".join(call.kwargs["text"] for call in fake_bot.send_message.call_args_list)
    assert long_note in all_sent  # 어디에도 잘리지 않고 전부 전달됨
    assert all(call.kwargs.get("parse_mode") is None for call in fake_bot.send_message.call_args_list)


async def test_wiki_health_job_sends_alert_and_keeps_it_out_of_raw(monkeypatch):
    # raw/는 위키 compile의 입력이라, "위키 compile이 실패했다"는 알림을 거기 남기면
    # 다음 compile이 그걸 그날의 일과로 읽어 위키에 적어 넣는다. chat_logs에는 남겨야
    # 사용자가 되물었을 때 봇이 자기가 한 말을 안다.
    saved_raw, saved_chat = [], []
    monkeypatch.setattr(scheduler, "check_wiki_health", lambda: "⚠️ LLM Wiki 갱신에 문제가 있어 보입니다.\n\n• 오늘 compile 기록이 오류로 끝났습니다.")
    monkeypatch.setattr(scheduler, "save_raw_chat_log", lambda *a: saved_raw.append(a))
    monkeypatch.setattr(scheduler, "save_chat_message", lambda *a: saved_chat.append(a))

    fake_bot = AsyncMock()
    monkeypatch.setattr(scheduler, "telegram_app", SimpleNamespace(bot=fake_bot))
    monkeypatch.setattr(scheduler, "target_chat_id", 999)

    await scheduler.run_wiki_health_check_job()

    sent = fake_bot.send_message.call_args.kwargs
    assert "LLM Wiki 갱신에 문제" in sent["text"]
    assert sent["parse_mode"] is None  # compile 로그의 원문 에러가 섞이므로 평문
    assert saved_chat and saved_chat[0][0] == "bot"
    assert saved_raw == []


async def test_wiki_health_job_stays_silent_when_healthy(monkeypatch):
    monkeypatch.setattr(scheduler, "check_wiki_health", lambda: None)

    fake_bot = AsyncMock()
    monkeypatch.setattr(scheduler, "telegram_app", SimpleNamespace(bot=fake_bot))
    monkeypatch.setattr(scheduler, "target_chat_id", 999)

    await scheduler.run_wiki_health_check_job()

    fake_bot.send_message.assert_not_called()


async def test_wiki_health_job_skips_when_no_target_chat(monkeypatch):
    monkeypatch.setattr(scheduler, "target_chat_id", None)
    called = []
    monkeypatch.setattr(scheduler, "check_wiki_health", lambda: called.append(1))

    await scheduler.run_wiki_health_check_job()

    assert called == []
