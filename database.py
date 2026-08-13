import sqlite3
from datetime import datetime
from typing import List, Dict, Any
from config import DB_PATH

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
def add_reminder(target_time_str: str, content: str) -> int:
    conn = get_db_connection()
    cursor = conn.cursor()
    now_str = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    # Clean target_time string format
    clean_target = target_time_str.replace("T", " ")
    cursor.execute(
        "INSERT INTO reminders (created_at, target_time, content, is_sent) VALUES (?, ?, ?, 0)",
        (now_str, clean_target, content)
    )
    reminder_id = cursor.lastrowid
    conn.commit()
    conn.close()
    return reminder_id

def get_due_reminders(current_time_str: str) -> List[Dict[str, Any]]:
    conn = get_db_connection()
    cursor = conn.cursor()
    clean_now = current_time_str.replace("T", " ")
    cursor.execute(
        "SELECT id, created_at, target_time, content FROM reminders WHERE target_time <= ? AND is_sent = 0",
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
