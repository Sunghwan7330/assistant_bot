import sqlite3

import pytest
from freezegun import freeze_time

from app import database
from app.database import (
    save_chat_message,
    get_recent_chat_logs,
    get_today_chat_logs,
    save_today_fact,
    get_today_facts,
    add_reminder,
    cancel_reminder,
    get_due_reminders,
    get_pending_reminders,
    init_db,
    get_job_last_run_date,
    mark_job_run,
    mark_reminder_sent,
    normalize_reminder_time,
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


# --- 알림 시각 검증 -----------------------------------------------------------
# get_due_reminders가 시각을 문자열로 비교하기 때문에, 형식이 아닌 값이 저장되면
# 어떤 ASCII 날짜보다도 큰 값이 되어 그 알림은 영원히 울리지 않았다 — 사용자에게는
# "예약되었습니다"라고 답해놓고서.


@pytest.mark.parametrize("raw, expected", [
    ("2026-09-15T09:00:00", "2026-09-15 09:00:00"),
    ("2026-09-15 09:00:00", "2026-09-15 09:00:00"),
    ("2026-09-15 09:00", "2026-09-15 09:00:00"),   # 초 생략도 받아준다
    ("  2026-09-15T09:00  ", "2026-09-15 09:00:00"),
])
def test_normalize_reminder_time_accepts_known_shapes(raw, expected):
    assert normalize_reminder_time(raw) == expected


@pytest.mark.parametrize("bad", ["내일 15시", "2026-09-15", "", None, "09:00", "2026-13-01 09:00"])
def test_normalize_reminder_time_rejects_everything_else(bad):
    with pytest.raises(ValueError):
        normalize_reminder_time(bad)


def test_add_reminder_refuses_unparseable_time():
    with pytest.raises(ValueError):
        add_reminder("내일 15시", "절대 울리지 않을 알림")

    assert [r for r in get_pending_reminders() if r["content"] == "절대 울리지 않을 알림"] == []


# --- 알림 조회/취소 -----------------------------------------------------------


def test_pending_reminders_are_listed_in_firing_order():
    later = add_reminder("2026-10-01 09:00:00", "나중 것")
    sooner = add_reminder("2026-09-20 09:00:00", "먼저 울릴 것")

    ids = [r["id"] for r in get_pending_reminders()]

    assert ids.index(sooner) < ids.index(later)


def test_sent_reminders_drop_out_of_the_pending_list():
    reminder_id = add_reminder("2026-09-21 09:00:00", "보낼 것")
    mark_reminder_sent(reminder_id)

    assert reminder_id not in [r["id"] for r in get_pending_reminders()]


def test_cancelled_reminder_never_becomes_due():
    reminder_id = add_reminder("2026-09-22 09:00:00", "취소할 것")

    cancelled = cancel_reminder(reminder_id)

    assert cancelled["content"] == "취소할 것"          # 무엇을 취소했는지 되짚어줄 수 있어야 한다
    assert reminder_id not in [r["id"] for r in get_pending_reminders()]
    assert reminder_id not in [r["id"] for r in get_due_reminders("2026-09-23 09:00:00")]


def test_cancelling_twice_or_cancelling_a_sent_reminder_returns_none():
    reminder_id = add_reminder("2026-09-24 09:00:00", "한 번만 취소되는 것")
    cancel_reminder(reminder_id)
    assert cancel_reminder(reminder_id) is None

    sent_id = add_reminder("2026-09-25 09:00:00", "이미 보낸 것")
    mark_reminder_sent(sent_id)
    assert cancel_reminder(sent_id) is None

    assert cancel_reminder(999999) is None


def test_cancelled_reminder_row_is_kept_not_deleted():
    # 번호를 잘못 눌렀을 때 되돌릴 여지를 남긴다 — 이 봇은 기록을 남기는 게 목적이다.
    reminder_id = add_reminder("2026-09-26 09:00:00", "지워지면 안 되는 것")
    cancel_reminder(reminder_id)

    conn = database.get_db_connection()
    row = conn.execute("SELECT content, cancelled_at FROM reminders WHERE id = ?", (reminder_id,)).fetchone()
    conn.close()

    assert row["content"] == "지워지면 안 되는 것"
    assert row["cancelled_at"] is not None


def test_init_db_adds_cancelled_at_to_a_pre_existing_table(tmp_path, monkeypatch):
    # cancelled_at은 나중에 생긴 컬럼이다. 운영 DB(8월부터 쓰던 것)에는 없으므로
    # init_db가 기동할 때 붙여줘야 하고, 두 번 돌아도 터지면 안 된다.
    db_path = tmp_path / "old.db"
    conn = sqlite3.connect(db_path)
    conn.execute("""CREATE TABLE reminders (
        id INTEGER PRIMARY KEY AUTOINCREMENT, created_at TEXT NOT NULL,
        target_time TEXT NOT NULL, content TEXT NOT NULL, is_sent INTEGER DEFAULT 0)""")
    conn.execute("INSERT INTO reminders (created_at, target_time, content) VALUES ('x', '2026-09-15 09:00:00', '기존 알림')")
    conn.commit()
    conn.close()

    monkeypatch.setattr(database, "DB_PATH", str(db_path))
    init_db()
    init_db()  # 두 번째 호출에서 "duplicate column name" 나면 안 된다

    assert get_pending_reminders()[0]["content"] == "기존 알림"  # 기존 행도 그대로 남는다


def test_job_run_date_is_recorded_and_overwritten():
    # 하루 한 번짜리 job이 오늘 이미 돌았는지 판단하는 근거. 프로세스가 죽어 있는 동안
    # 지나간 cron을 APScheduler가 메워주지 않아서, 재시작 보정이 이 기록에 의존한다.
    assert get_job_last_run_date("wiki_health_check") is None  # 한 번도 안 돌았으면 None

    mark_job_run("wiki_health_check", "2026-09-15")
    assert get_job_last_run_date("wiki_health_check") == "2026-09-15"

    mark_job_run("wiki_health_check", "2026-09-16")  # 같은 job은 행이 늘지 않고 갱신된다
    assert get_job_last_run_date("wiki_health_check") == "2026-09-16"

    mark_job_run("다른_job", "2026-09-15")  # job별로 따로 관리된다
    assert get_job_last_run_date("wiki_health_check") == "2026-09-16"


def test_init_db_adds_job_runs_to_a_pre_existing_db(tmp_path, monkeypatch):
    # job_runs도 나중에 생긴 테이블이라 운영 DB에는 없다.
    db_path = tmp_path / "old2.db"
    sqlite3.connect(db_path).close()

    monkeypatch.setattr(database, "DB_PATH", str(db_path))
    init_db()
    init_db()

    assert get_job_last_run_date("wiki_health_check") is None
    mark_job_run("wiki_health_check", "2026-09-15")
    assert get_job_last_run_date("wiki_health_check") == "2026-09-15"
