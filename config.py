import os
from pathlib import Path
from dotenv import load_dotenv

# Load .env if present
env_path = Path(__file__).parent / ".env"
load_dotenv(dotenv_path=env_path)

TELEGRAM_BOT_TOKEN = os.getenv("TELEGRAM_BOT_TOKEN", "")
ALLOWED_TELEGRAM_USER_ID = os.getenv("ALLOWED_TELEGRAM_USER_ID", "")
GEMINI_API_KEY = os.getenv("GEMINI_API_KEY", "")
GEMINI_MODEL = os.getenv("GEMINI_MODEL", "gemini-3.6-flash")
OBSIDIAN_VAULT_PATH = os.getenv("OBSIDIAN_VAULT_PATH", "/home/chak1212/obsidian_vault")
DB_PATH = os.getenv("DB_PATH", "assistant.db")
CHROMA_DB_DIR = os.getenv("CHROMA_DB_DIR", "chroma_db")

# Proactive Check-in schedule times (Cron format: hour, minute)
CHECKIN_SCHEDULES = [
    {"name": "morning_checkin", "hour": 9, "minute": 0, "topic": "출근 및 하루 시작 레포트"},
    {"name": "lunch_checkin", "hour": 12, "minute": 30, "topic": "점심 식사 메뉴 확인"},
    {"name": "evening_checkin", "hour": 18, "minute": 30, "topic": "퇴근 및 저녁 일정 확인"},
    {"name": "night_checkin", "hour": 22, "minute": 30, "topic": "하루 마무리 체크"},
]

# Ensure Obsidian Vault directory exists
def ensure_directories():
    os.makedirs(OBSIDIAN_VAULT_PATH, exist_ok=True)
    os.makedirs(os.path.join(OBSIDIAN_VAULT_PATH, "Daily Notes"), exist_ok=True)
    os.makedirs(CHROMA_DB_DIR, exist_ok=True)
