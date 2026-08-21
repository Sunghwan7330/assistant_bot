from freezegun import freeze_time

from database import (
    save_chat_message,
    get_recent_chat_logs,
    get_today_chat_logs,
    save_today_fact,
    get_today_facts,
    add_reminder,
    get_due_reminders,
    mark_reminder_sent,
)


def test_save_and_get_today_facts():
    assert get_today_facts("2026-08-19") == []

    save_today_fact("2026-08-19", "아침 7시 기상")
    save_today_fact("2026-08-19", "점심은 김밥")

    facts = get_today_facts("2026-08-19")
    assert facts == ["아침 7시 기상", "점심은 김밥"]


def test_today_facts_are_scoped_by_date():
    save_today_fact("2026-08-19", "오늘 사실")
    save_today_fact("2026-08-18", "어제 사실")

    assert get_today_facts("2026-08-19") == ["오늘 사실"]
    assert get_today_facts("2026-08-18") == ["어제 사실"]


def test_save_and_get_recent_chat_logs_are_chronological():
    save_chat_message("user", "첫 메시지")
    save_chat_message("bot", "응답")
    save_chat_message("user", "두번째 메시지")

    logs = get_recent_chat_logs(limit=2)

    assert [log["message_text"] for log in logs] == ["응답", "두번째 메시지"]


def test_get_today_chat_logs_filters_by_date_prefix():
    # save_chat_message는 datetime.now()로 타임스탬프를 찍으므로, 테스트가 실행되는
    # 실제 날짜와 무관하게 결정론적으로 돌도록 시각을 고정한다.
    with freeze_time("2026-08-19 12:00:00"):
        save_chat_message("user", "오늘 메시지")
    with freeze_time("2026-08-18 12:00:00"):
        save_chat_message("user", "어제 메시지")

    logs = get_today_chat_logs("2026-08-19")

    assert len(logs) == 1
    assert logs[0]["message_text"] == "오늘 메시지"
    assert logs[0]["timestamp"].startswith("2026-08-19")


def test_reminder_lifecycle():
    reminder_id = add_reminder("2026-08-19T10:00:00", "약 먹기")

    due = get_due_reminders("2026-08-19 10:00:00")
    assert len(due) == 1
    assert due[0]["id"] == reminder_id
    assert due[0]["content"] == "약 먹기"

    not_yet_due = get_due_reminders("2026-08-19 09:59:59")
    assert not_yet_due == []

    mark_reminder_sent(reminder_id)
    assert get_due_reminders("2026-08-19 10:00:00") == []
