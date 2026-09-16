"""
app 패키지의 모듈(app.config, app.database, ...)들이 실제 .env 값 대신 격리된
임시 경로를 쓰도록, 어떤 프로젝트 모듈이든 import되기 전에 환경변수부터
세팅한다. python-dotenv의 load_dotenv()는 기본적으로 이미 설정된 환경변수를
덮어쓰지 않으므로(override=False), 여기서 먼저 값을 넣어두면 config.py가
.env 대신 이 값을 그대로 쓰게 된다.

절대 실제 옵시디언 볼트/운영 DB를 건드리지 않기 위한 안전장치.
"""
import os
import sqlite3
import sys
import tempfile
from pathlib import Path

_TEST_TMP_DIR = tempfile.mkdtemp(prefix="telegram_bot_test_")

os.environ.setdefault("TELEGRAM_BOT_TOKEN", "test-token")
os.environ.setdefault("ALLOWED_TELEGRAM_USER_ID", "12345")
os.environ.setdefault("GEMINI_API_KEY", "")  # 비워둬서 provider.available이 False로 유지되게 함 (실제 API 호출 방지)
os.environ.setdefault("ANTHROPIC_API_KEY", "")
os.environ.setdefault("LLM_PROVIDER", "gemini")
os.environ.setdefault("OBSIDIAN_VAULT_PATH", os.path.join(_TEST_TMP_DIR, "vault"))
os.environ.setdefault("DB_PATH", os.path.join(_TEST_TMP_DIR, "test.db"))
os.environ.setdefault("LOG_DIR", os.path.join(_TEST_TMP_DIR, "logs"))

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import pytest

from app.config import ensure_directories, DB_PATH
from app.database import init_db


@pytest.fixture(scope="session", autouse=True)
def _test_environment():
    ensure_directories()
    init_db()
    yield


@pytest.fixture(autouse=True)
def _clean_db():
    """테스트마다 DB 테이블을 비워서 서로 영향을 주지 않게 한다."""
    conn = sqlite3.connect(DB_PATH)
    conn.execute("DELETE FROM chat_logs")
    conn.execute("DELETE FROM today_facts")
    conn.execute("DELETE FROM reminders")
    conn.execute("DELETE FROM job_runs")
    conn.commit()
    conn.close()
    yield
