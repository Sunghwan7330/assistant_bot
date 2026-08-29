import os
import re
from datetime import datetime
from typing import Optional
from config import OBSIDIAN_VAULT_PATH

_DATE_RE = re.compile(r"^\d{4}-\d{2}-\d{2}$")

def save_raw_chat_log(date_str: str, sender: str, text: str) -> None:
    """
    Appends raw conversation messages to Vault/raw/YYYY-MM-DD.md in real-time.
    """
    raw_dir = os.path.join(OBSIDIAN_VAULT_PATH, "raw")
    os.makedirs(raw_dir, exist_ok=True)
    
    file_path = os.path.join(raw_dir, f"{date_str}.md")
    time_str = datetime.now().strftime("%H:%M:%S")
    
    # Write header if new file
    is_new = not os.path.exists(file_path)
    with open(file_path, "a", encoding="utf-8") as f:
        if is_new:
            f.write(f"# {date_str} Raw Conversation Log\n\n")
        f.write(f"[{time_str}] [{sender.upper()}] {text}\n\n")

def save_daily_note(date_str: str, markdown_content: str) -> str:
    """
    Saves the generated markdown string to Vault/Daily Notes/YYYY-MM-DD.md.
    """
    daily_notes_dir = os.path.join(OBSIDIAN_VAULT_PATH, "Daily Notes")
    os.makedirs(daily_notes_dir, exist_ok=True)
    
    file_path = os.path.join(daily_notes_dir, f"{date_str}.md")
    with open(file_path, "w", encoding="utf-8") as f:
        f.write(markdown_content)

    return file_path


def read_daily_note(date_str: str) -> Optional[str]:
    """
    Vault/Daily Notes/{date_str}.md를 읽어서 반환한다. LLM이 tool call로 넘기는
    날짜 문자열이라 형식부터 검증한다 (YYYY-MM-DD 형태가 아니면 경로 조작 방지
    차원에서도 바로 거부). 파일이 없으면 None — "그 날짜엔 일기가 없다"와
    "형식이 잘못됐다"를 호출자가 구분할 수 있게 예외 대신 None을 쓴다.
    """
    if not _DATE_RE.match(date_str):
        raise ValueError(f"날짜 형식이 올바르지 않습니다 (YYYY-MM-DD 필요): {date_str}")

    file_path = os.path.join(OBSIDIAN_VAULT_PATH, "Daily Notes", f"{date_str}.md")
    if not os.path.exists(file_path):
        return None
    with open(file_path, "r", encoding="utf-8") as f:
        return f.read()
