import sqlite3
from contextlib import contextmanager
from datetime import datetime
from typing import Any, Dict, Iterator, List, Optional
from app.config import DB_PATH

TIMESTAMP_FORMAT = "%Y-%m-%d %H:%M:%S"

# 알림을 조회하는 세 함수(get_pending/get_due/cancel)가 돌려주는 공통 컬럼.
# 한 곳에 모아두면 조회 결과의 모양이 함수마다 어긋날 일이 없다.
_REMINDER_COLUMNS = "id, created_at, target_time, content"


def _now_str() -> str:
    return datetime.now().strftime(TIMESTAMP_FORMAT)


def get_db_connection() -> sqlite3.Connection:
    conn = sqlite3.connect(DB_PATH)
    conn.row_factory = sqlite3.Row
    return conn


@contextmanager
def _cursor(commit: bool = False) -> Iterator[sqlite3.Cursor]:
    """
    커넥션 열기 -> 커서 -> (필요하면) commit -> 반드시 close.

    이 파일의 모든 쿼리가 이 네 줄을 각자 복붙하고 있었고, 중간에 early return이
    있는 함수(cancel_reminder)에서는 그 자리마다 close()를 다시 적어야 했다.
    여기 하나로 모아서 각 함수엔 실제 SQL만 남긴다 — 예외가 나도 close는 보장된다.
    """
    conn = get_db_connection()
    try:
        yield conn.cursor()
        if commit:
            conn.commit()
    finally:
        conn.close()


def init_db() -> None:
    with _cursor(commit=True) as cursor:
        # Table 1: Chat logs
        cursor.execute("""
        CREATE TABLE IF NOT EXISTS chat_logs (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            timestamp TEXT NOT NULL,
            sender TEXT NOT NULL,
            message_text TEXT NOT NULL
        )
        """)

        # Table 2: Daily Extracted Facts
        cursor.execute("""
        CREATE TABLE IF NOT EXISTS today_facts (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            date_str TEXT NOT NULL,
            timestamp TEXT NOT NULL,
            fact_text TEXT NOT NULL
        )
        """)

        # Table 3: Reminders Queue
        cursor.execute("""
        CREATE TABLE IF NOT EXISTS reminders (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            created_at TEXT NOT NULL,
            target_time TEXT NOT NULL,
            content TEXT NOT NULL,
            is_sent INTEGER DEFAULT 0
        )
        """)

        # cancelled_at 컬럼 추가 (나중에 생긴 컬럼이라 기존 DB에는 없다). is_sent를
        # 재활용해서 취소를 표현하지 않는 이유는 "보냈다"와 "취소됐다"가 서로 다른
        # 사실이고, 둘을 한 컬럼에 섞으면 나중에 구분할 방법이 없어서다.
        existing = {row["name"] for row in cursor.execute("PRAGMA table_info(reminders)")}
        if "cancelled_at" not in existing:
            cursor.execute("ALTER TABLE reminders ADD COLUMN cancelled_at TEXT")

        # Table 4: 하루 한 번짜리 job이 오늘 이미 돌았는지. 프로세스가 죽어 있는 동안
        # 지나간 cron은 APScheduler가 그냥 건너뛰므로(메모리 jobstore라 밀린 실행이
        # 남지 않는다), 재시작 때 "오늘 건 아직 안 돌았다"를 알아야 보정할 수 있다.
        cursor.execute("""
        CREATE TABLE IF NOT EXISTS job_runs (
            job_name TEXT PRIMARY KEY,
            last_run_date TEXT NOT NULL
        )
        """)


# Chat Log Functions
def save_chat_message(sender: str, message_text: str) -> None:
    with _cursor(commit=True) as cursor:
        cursor.execute(
            "INSERT INTO chat_logs (timestamp, sender, message_text) VALUES (?, ?, ?)",
            (_now_str(), sender, message_text)
        )


def get_recent_chat_logs(limit: int = 15) -> List[Dict[str, Any]]:
    """최근 limit개의 대화를, 오래된 것부터(=대화 순서대로)."""
    with _cursor() as cursor:
        cursor.execute(
            "SELECT timestamp, sender, message_text FROM chat_logs ORDER BY id DESC LIMIT ?",
            (limit,)
        )
        rows = cursor.fetchall()
    return [dict(row) for row in reversed(rows)]


def get_today_chat_logs(date_str: str) -> List[Dict[str, Any]]:
    with _cursor() as cursor:
        cursor.execute(
            "SELECT timestamp, sender, message_text FROM chat_logs WHERE timestamp LIKE ? ORDER BY id ASC",
            (f"{date_str}%",)
        )
        rows = cursor.fetchall()
    return [dict(row) for row in rows]


# Daily Facts Functions
def save_today_fact(date_str: str, fact_text: str) -> None:
    with _cursor(commit=True) as cursor:
        cursor.execute(
            "INSERT INTO today_facts (date_str, timestamp, fact_text) VALUES (?, ?, ?)",
            (date_str, _now_str(), fact_text)
        )


def get_today_facts(date_str: str) -> List[str]:
    with _cursor() as cursor:
        cursor.execute(
            "SELECT fact_text FROM today_facts WHERE date_str = ? ORDER BY id ASC",
            (date_str,)
        )
        rows = cursor.fetchall()
    return [row["fact_text"] for row in rows]


# Job Run Functions
def get_job_last_run_date(job_name: str) -> Optional[str]:
    """job_name이 마지막으로 완료된 날짜(YYYY-MM-DD). 한 번도 안 돌았으면 None."""
    with _cursor() as cursor:
        cursor.execute("SELECT last_run_date FROM job_runs WHERE job_name = ?", (job_name,))
        row = cursor.fetchone()
    return row["last_run_date"] if row else None


def mark_job_run(job_name: str, date_str: str) -> None:
    with _cursor(commit=True) as cursor:
        cursor.execute(
            "INSERT INTO job_runs (job_name, last_run_date) VALUES (?, ?) "
            "ON CONFLICT(job_name) DO UPDATE SET last_run_date = excluded.last_run_date",
            (job_name, date_str)
        )


# Reminder Functions
REMINDER_TIME_FORMAT = TIMESTAMP_FORMAT
_ACCEPTED_REMINDER_FORMATS = (REMINDER_TIME_FORMAT, "%Y-%m-%d %H:%M")


def normalize_reminder_time(target_time_str: str) -> str:
    """
    LLM이 만들어낸 알림 시각을 "YYYY-MM-DD HH:MM:SS" 하나로 정규화한다. 형식이
    아니면 ValueError.

    get_due_reminders가 시각을 **문자열로** 비교하기 때문에 이 검증이 필요하다.
    예전엔 .replace("T", " ")만 하고 그대로 저장해서, LLM이 "내일 15시" 같은 걸
    넣으면 어떤 ASCII 날짜 문자열보다도 큰 값이 되어 그 알림은 영원히 울리지
    않았다 — 사용자에게는 "예약되었습니다"라고 답해놓고서. 실패하려면 여기서
    시끄럽게 실패해야 호출부가 사용자에게 사실대로 알릴 수 있다.

    과거 시각은 거부하지 않는다. 다음 1분 폴링에서 바로 울리는데, 그건 눈에 보이고
    사용자가 바로잡을 수 있는 동작이라 조용히 사라지는 것보다 낫다.
    """
    cleaned = (target_time_str or "").strip().replace("T", " ")
    for fmt in _ACCEPTED_REMINDER_FORMATS:
        try:
            return datetime.strptime(cleaned, fmt).strftime(REMINDER_TIME_FORMAT)
        except ValueError:
            continue
    raise ValueError(f"알림 시각 형식이 올바르지 않습니다 (YYYY-MM-DD HH:MM[:SS] 필요): {target_time_str!r}")


def add_reminder(target_time_str: str, content: str) -> int:
    clean_target = normalize_reminder_time(target_time_str)
    with _cursor(commit=True) as cursor:
        cursor.execute(
            "INSERT INTO reminders (created_at, target_time, content, is_sent) VALUES (?, ?, ?, 0)",
            (_now_str(), clean_target, content)
        )
        return cursor.lastrowid


def get_pending_reminders() -> List[Dict[str, Any]]:
    """아직 보내지 않았고 취소되지도 않은 알림을, 울릴 순서대로."""
    with _cursor() as cursor:
        cursor.execute(
            f"SELECT {_REMINDER_COLUMNS} FROM reminders "
            "WHERE is_sent = 0 AND cancelled_at IS NULL ORDER BY target_time ASC, id ASC"
        )
        rows = cursor.fetchall()
    return [dict(row) for row in rows]


def get_due_reminders(current_time_str: str) -> List[Dict[str, Any]]:
    """울릴 시각이 된, 아직 안 보냈고 취소되지도 않은 알림."""
    clean_now = current_time_str.replace("T", " ")
    with _cursor() as cursor:
        cursor.execute(
            f"SELECT {_REMINDER_COLUMNS} FROM reminders "
            "WHERE target_time <= ? AND is_sent = 0 AND cancelled_at IS NULL",
            (clean_now,)
        )
        rows = cursor.fetchall()
    return [dict(row) for row in rows]


def cancel_reminder(reminder_id: int) -> Optional[Dict[str, Any]]:
    """
    취소한 알림을 돌려주고, 취소할 게 없으면 None. 호출부가 "5번 알림을
    취소했습니다"처럼 무엇을 취소했는지 되짚어줄 수 있어야 오취소를 알아챈다.

    행을 지우지 않고 cancelled_at만 채운다 — 잘못된 번호를 눌렀을 때 되돌릴 여지가
    남고, 이 봇은 애초에 기록을 남기는 게 목적이다.
    """
    with _cursor(commit=True) as cursor:
        cursor.execute(
            f"SELECT {_REMINDER_COLUMNS} FROM reminders "
            "WHERE id = ? AND is_sent = 0 AND cancelled_at IS NULL",
            (reminder_id,)
        )
        row = cursor.fetchone()
        if row is None:
            return None

        cursor.execute(
            "UPDATE reminders SET cancelled_at = ? WHERE id = ?",
            (_now_str(), reminder_id)
        )
        return dict(row)


def mark_reminder_sent(reminder_id: int) -> None:
    with _cursor(commit=True) as cursor:
        cursor.execute("UPDATE reminders SET is_sent = 1 WHERE id = ?", (reminder_id,))
