import os
from datetime import datetime
from typing import List, Dict, Any
from config import OBSIDIAN_VAULT_PATH, ensure_directories

ensure_directories()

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
    Saves the generated markdown string to Vault/Daily Notes/YYYY-MM-DD.md
    and updates ChromaDB vector index.
    """
    daily_notes_dir = os.path.join(OBSIDIAN_VAULT_PATH, "Daily Notes")
    os.makedirs(daily_notes_dir, exist_ok=True)
    
    file_path = os.path.join(daily_notes_dir, f"{date_str}.md")
    with open(file_path, "w", encoding="utf-8") as f:
        f.write(markdown_content)

    return file_path
