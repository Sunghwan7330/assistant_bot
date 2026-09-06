import sqlite3
from datetime import datetime
from typing import Any, Dict, List, Optional
from app.config import DB_PATH

def get_db_connection():
    conn = sqlite3.connect(DB_PATH)
    conn.row_factory = sqlite3.Row
    return conn

def init_db():
    conn = get_db_connection()
    cursor = conn.cursor()
    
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

    conn.commit()
    conn.close()

# Chat Log Functions
def save_chat_message(sender: str, message_text: str) -> None:
    conn = get_db_connection()
    cursor = conn.cursor()
    now_str = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    cursor.execute(
        "INSERT INTO chat_logs (timestamp, sender, message_text) VALUES (?, ?, ?)",
        (now_str, sender, message_text)
    )
    conn.commit()
    conn.close()

def get_recent_chat_logs(limit: int = 15) -> List[Dict[str, Any]]:
    conn = get_db_connection()
    cursor = conn.cursor()
    cursor.execute(
        "SELECT timestamp, sender, message_text FROM chat_logs ORDER BY id DESC LIMIT ?",
        (limit,)
    )
    rows = cursor.fetchall()
    conn.close()
    
    logs = [dict(row) for row in reversed(rows)]
    return logs

def get_today_chat_logs(date_str: str) -> List[Dict[str, Any]]:
    conn = get_db_connection()
    cursor = conn.cursor()
    cursor.execute(
        "SELECT timestamp, sender, message_text FROM chat_logs WHERE timestamp LIKE ? ORDER BY id ASC",
        (f"{date_str}%",)
    )
    rows = cursor.fetchall()
    conn.close()
    return [dict(row) for row in rows]

# Daily Facts Functions
def save_today_fact(date_str: str, fact_text: str) -> None:
    conn = get_db_connection()
    cursor = conn.cursor()
    now_str = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    cursor.execute(
        "INSERT INTO today_facts (date_str, timestamp, fact_text) VALUES (?, ?, ?)",
        (date_str, now_str, fact_text)
    )
    conn.commit()
    conn.close()

def get_today_facts(date_str: str) -> List[str]:
    conn = get_db_connection()
    cursor = conn.cursor()
    cursor.execute(
        "SELECT fact_text FROM today_facts WHERE date_str = ? ORDER BY id ASC",
        (date_str,)
    )
    rows = cursor.fetchall()
    conn.close()
    return [row["fact_text"] for row in rows]

# Reminder Functions
REMINDER_TIME_FORMAT = "%Y-%m-%d %H:%M:%S"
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
    conn = get_db_connection()
    cursor = conn.cursor()
    now_str = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    clean_target = normalize_reminder_time(target_time_str)
    cursor.execute(
        "INSERT INTO reminders (created_at, target_time, content, is_sent) VALUES (?, ?, ?, 0)",
        (now_str, clean_target, content)
    )
    reminder_id = cursor.lastrowid
    conn.commit()
    conn.close()
    return reminder_id


def get_pending_reminders() -> List[Dict[str, Any]]:
    """아직 보내지 않았고 취소되지도 않은 알림을, 울릴 순서대로."""
    conn = get_db_connection()
    cursor = conn.cursor()
    cursor.execute(
        "SELECT id, created_at, target_time, content FROM reminders "
        "WHERE is_sent = 0 AND cancelled_at IS NULL ORDER BY target_time ASC, id ASC"
    )
    rows = cursor.fetchall()
    conn.close()
    return [dict(row) for row in rows]


def cancel_reminder(reminder_id: int) -> Optional[Dict[str, Any]]:
    """
    취소한 알림을 돌려주고, 취소할 게 없으면 None. 호출부가 "5번 알림을
    취소했습니다"처럼 무엇을 취소했는지 되짚어줄 수 있어야 오취소를 알아챈다.

    행을 지우지 않고 cancelled_at만 채운다 — 잘못된 번호를 눌렀을 때 되돌릴 여지가
    남고, 이 봇은 애초에 기록을 남기는 게 목적이다.
    """
    conn = get_db_connection()
    cursor = conn.cursor()
    cursor.execute(
        "SELECT id, created_at, target_time, content FROM reminders "
        "WHERE id = ? AND is_sent = 0 AND cancelled_at IS NULL",
        (reminder_id,)
    )
    row = cursor.fetchone()
    if row is None:
        conn.close()
        return None

    cursor.execute(
        "UPDATE reminders SET cancelled_at = ? WHERE id = ?",
        (datetime.now().strftime("%Y-%m-%d %H:%M:%S"), reminder_id)
    )
    conn.commit()
    conn.close()
    return dict(row)

def get_due_reminders(current_time_str: str) -> List[Dict[str, Any]]:
    conn = get_db_connection()
    cursor = conn.cursor()
    clean_now = current_time_str.replace("T", " ")
    cursor.execute(
        "SELECT id, created_at, target_time, content FROM reminders "
        "WHERE target_time <= ? AND is_sent = 0 AND cancelled_at IS NULL",
        (clean_now,)
    )
    rows = cursor.fetchall()
    conn.close()
    return [dict(row) for row in rows]

def mark_reminder_sent(reminder_id: int) -> None:
    conn = get_db_connection()
    cursor = conn.cursor()
    cursor.execute(
        "UPDATE reminders SET is_sent = 1 WHERE id = ?",
        (reminder_id,)
    )
    conn.commit()
    conn.close()
