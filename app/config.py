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
# "gemini", "claude"(API), "claude_cli"(Claude Code CLI, 구독 인증) —
# llm_providers.get_provider()가 이 값으로 프로바이더를 고른다.
LLM_PROVIDER = os.getenv("LLM_PROVIDER", "gemini").strip().lower()
# LLM_PROVIDER=claude_cli 전용. 경로가 PATH에 없으면 ~/.local/bin/claude(공식
# 설치 위치)도 찾아본다 — cron/systemd로 띄우면 PATH에 그게 없을 수 있다.
CLAUDE_CLI_PATH = os.getenv("CLAUDE_CLI_PATH", "claude")
CLAUDE_CLI_MODEL = os.getenv("CLAUDE_CLI_MODEL", "") or CLAUDE_MODEL
# 한 번의 CLI 호출(도구 왕복 포함)이 이 시간(초)을 넘기면 프로세스를 죽이고 실패로 친다.
# builtin 모드 대화 응답은 보통 15~30초(2026-12-02 실측)라 여유를 둔다.
CLAUDE_CLI_TIMEOUT = float(os.getenv("CLAUDE_CLI_TIMEOUT", "180"))
# 대화 응답(generate_with_tools)에서 CLI에 줄 도구.
# "mcp": app.mcp_tool_server로 bot_tools의 3개 도구만 준다.
# "builtin": CLI 내장 Read/Grep/Glob으로 볼트(wiki, Daily Notes, raw)를 직접 읽게 한다.
#            읽는 횟수가 늘어 느리지만(약 10초 → 15~30초) 더 많은 기록을 참고한다.
CLAUDE_CLI_TOOLS = os.getenv("CLAUDE_CLI_TOOLS", "builtin").strip().lower()
OBSIDIAN_VAULT_PATH = os.getenv("OBSIDIAN_VAULT_PATH", "/home/user/obsidian_vault")
# 별도의 LLM Wiki 프로젝트가 관리하는 지식베이스. 이 봇은 읽기만 하고 절대 쓰지
# 않는다 (ensure_directories()에 WIKI_DIR을 넣지 않는 것도 그래서 의도적임).
WIKI_DIR = os.getenv("WIKI_DIR", os.path.join(OBSIDIAN_VAULT_PATH, "wiki"))
# 볼트의 02:00 cron이 남기는 위키 compile 로그. wiki_health.py가 읽기만 한다.
COMPILE_LOG_DIR = os.getenv("COMPILE_LOG_DIR", os.path.join(OBSIDIAN_VAULT_PATH, ".compile-logs"))


def _root_relative(path: str) -> str:
    """
    상대경로를 실행 위치(cwd)가 아니라 레포 루트 기준으로 푼다.

    예전엔 cwd 기준이었다. crontab의 `*/10 * * * * .../bot.sh start`는 $HOME에서
    돌기 때문에, 2026-10-17 봇이 한 번 죽은 뒤 cron이 다시 띄운 봇은 ~/assistant.db와
    ~/logs를 새로 만들어 썼다 — 그 전 두 달치 대화·fact는 레포의 assistant.db에 남은
    채로 6주 넘게 둘로 갈라져 있었다(2026-12-01에 발견해 하나로 합침).
    """
    return path if os.path.isabs(path) else str(PROJECT_ROOT / path)


DB_PATH = _root_relative(os.getenv("DB_PATH", "assistant.db"))
LOG_DIR = _root_relative(os.getenv("LOG_DIR", "logs"))
NOTIFY_ERRORS_TO_TELEGRAM = os.getenv("NOTIFY_ERRORS_TO_TELEGRAM", "false").lower() == "true"

PROMPTS_DIR = Path(__file__).resolve().parent / "prompts"

# 능동형 체크인 시각 (cron: hour, minute).
# 시각은 "봇이 묻기 좋은 때"가 아니라 "사용자가 실제로 답하는 때"에 맞춘다. 2026-08~09
# 로그 기준 체크인 후 60분 내 응답은 아침 18/25·점심 17/28로 준수했는데 저녁(18:30)만
# 9/23에 중앙 지연 93분이었다 — 그 시각엔 아직 퇴근 중이라 "나중에"가 되고, 정작 저녁
# 이야기는 20~22시에 몰려서 들어왔다. 그래서 저녁 체크인을 20:30으로 옮겼다.
#
# 네 체크인은 역할이 다르다 (주제 문자열이 prompts/proactive_checkin.md의 분기 키다).
# 2026-11-29~12-07 기준 사용자 메시지의 대부분이 20시~새벽 1시에 하루치를 몰아서
# 들어왔고, 09:00·12:30·20:30 체크인은 거의 답을 못 받으면서 서로 비슷한 말을
# 반복했다(12/4엔 네 번 다 "연차 마지막 날 ~이네요"로 시작). 그래서:
# - 아침은 묻는 대신 알려주는 브리핑,
# - 점심·저녁은 오늘 사용자가 한 마디도 안 했어도 보낸다. 12/7~12/11엔 그런 날 LLM 호출 없이
#   건너뛰었는데, 사용자는 "답이 없어도 알아서 보내던" 체크인이 사라진 걸 아쉬워했다 —
#   대신 같은 소재를 되풀이하지 않는 건 프롬프트가 맡는다,
# - 밤은 "기분이 어땠냐" 대신 내일을 준비하는 질문 — 9일간 감정 질문 응답이 0건이었다.
CHECKIN_SCHEDULES = [
    {"name": "morning_checkin", "hour": 9, "minute": 0, "topic": "아침 브리핑"},
    {"name": "lunch_checkin", "hour": 12, "minute": 30, "topic": "낮 대화 이어가기"},
    {"name": "evening_checkin", "hour": 20, "minute": 30, "topic": "저녁 대화 이어가기"},
    {"name": "night_checkin", "hour": 22, "minute": 30, "topic": "내일 준비"},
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
