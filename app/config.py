import os
from pathlib import Path
from dotenv import load_dotenv

# .env는 패키지(app/)가 아니라 프로젝트 루트에 있다.
PROJECT_ROOT = Path(__file__).resolve().parent.parent

# Load .env if present
env_path = PROJECT_ROOT / ".env"
load_dotenv(dotenv_path=env_path)

TELEGRAM_BOT_TOKEN = os.getenv("TELEGRAM_BOT_TOKEN", "")
ALLOWED_TELEGRAM_USER_ID = os.getenv("ALLOWED_TELEGRAM_USER_ID", "")
GEMINI_API_KEY = os.getenv("GEMINI_API_KEY", "")
GEMINI_MODEL = os.getenv("GEMINI_MODEL", "gemini-3.6-flash")
ANTHROPIC_API_KEY = os.getenv("ANTHROPIC_API_KEY", "")
CLAUDE_MODEL = os.getenv("CLAUDE_MODEL", "claude-sonnet-5")
# "gemini" 또는 "claude" — llm_providers.get_provider()가 이 값으로 프로바이더를 고른다.
LLM_PROVIDER = os.getenv("LLM_PROVIDER", "gemini").strip().lower()
OBSIDIAN_VAULT_PATH = os.getenv("OBSIDIAN_VAULT_PATH", "/home/chak1212/obsidian_vault")
# 별도의 LLM Wiki 프로젝트가 관리하는 지식베이스. 이 봇은 읽기만 하고 절대 쓰지
# 않는다 (ensure_directories()에 WIKI_DIR을 넣지 않는 것도 그래서 의도적임).
WIKI_DIR = os.getenv("WIKI_DIR", os.path.join(OBSIDIAN_VAULT_PATH, "wiki"))
# 볼트의 02:00 cron이 남기는 위키 compile 로그. wiki_health.py가 읽기만 한다.
COMPILE_LOG_DIR = os.getenv("COMPILE_LOG_DIR", os.path.join(OBSIDIAN_VAULT_PATH, ".compile-logs"))
DB_PATH = os.getenv("DB_PATH", "assistant.db")
LOG_DIR = os.getenv("LOG_DIR", "logs")
NOTIFY_ERRORS_TO_TELEGRAM = os.getenv("NOTIFY_ERRORS_TO_TELEGRAM", "false").lower() == "true"

PROMPTS_DIR = Path(__file__).resolve().parent / "prompts"

# Proactive Check-in schedule times (Cron format: hour, minute)
CHECKIN_SCHEDULES = [
    {"name": "morning_checkin", "hour": 9, "minute": 0, "topic": "출근 및 하루 시작 레포트"},
    {"name": "lunch_checkin", "hour": 12, "minute": 30, "topic": "점심 식사 메뉴 확인"},
    {"name": "evening_checkin", "hour": 18, "minute": 30, "topic": "퇴근 및 저녁 일정 확인"},
    {"name": "night_checkin", "hour": 22, "minute": 30, "topic": "하루 마무리 체크"},
]

# 위키 갱신 상태 점검 시각. 볼트 cron(02:00)이 끝난 뒤여야 한다.
WIKI_HEALTH_CHECK = {"hour": 9, "minute": 5}

def ensure_directories():
    os.makedirs(OBSIDIAN_VAULT_PATH, exist_ok=True)
    os.makedirs(os.path.join(OBSIDIAN_VAULT_PATH, "Daily Notes"), exist_ok=True)
    os.makedirs(os.path.join(OBSIDIAN_VAULT_PATH, "raw"), exist_ok=True)
    os.makedirs(LOG_DIR, exist_ok=True)
    os.makedirs(PROMPTS_DIR, exist_ok=True)

def get_prompt(prompt_name: str) -> str:
    """
    Reads prompt text from app/prompts/<prompt_name>.md
    """
    filepath = PROMPTS_DIR / f"{prompt_name}.md"
    if not filepath.exists():
        return ""
    with open(filepath, "r", encoding="utf-8") as f:
        return f.read()
