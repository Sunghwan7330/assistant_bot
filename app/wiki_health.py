"""
LLM Wiki가 실제로 갱신되고 있는지 감시한다.

위키 갱신은 이 레포 밖(볼트의 02:00 cron이 `claude -p "compile"`을 돌린다)에서
일어나고, **실패해도 아무도 모른다**. 실제로 2026-09-12 02:00 실행이 API 429
("You've hit your session limit")로 중간에 끊겼는데 cron 스크립트는 `exit code: 0`을
찍고 조용히 끝났다 — `claude -p`가 API 오류에도 0으로 종료하기 때문이다. 그래서
종료 코드는 신호로 쓸 수 없고, 로그 본문과 위키 자체의 커서를 봐야 한다.

이게 방치되면 조용히 나빠지는 것들: 능동형 체크인이 참고하는 `wiki/schedule/`의
일정·기념일이 낡고, `wiki/나.md` 프로필이 멈추고, search_memory가 최근 기록을 못 찾는다.

이 모듈은 두 가지만 본다:
  (a) `wiki/log.md`의 ingest 커서가 어제까지 와 있는가 — 위키가 실제로 뒤처졌는지
      알려주는 진짜 신호. 왜 실패했는지는 몰라도 "며칠 밀렸다"는 확실하다.
  (b) 오늘자 compile 로그가 있다면, 그게 정상으로 끝났는가 — (a)로는 안 잡히는
      경우를 잡는다. 9/12가 딱 그랬다: 커서는 9/11까지 전진시켜 놓고 그 뒤 작업
      중에 429로 끊겨서, 커서만 보면 멀쩡해 보였다.

"오늘 로그가 아예 없다"는 것만으로는 경고하지 않는다 — cron 주기를 바꿨거나 수동
운영으로 전환한 경우 오탐이 되고, 그래서 위키가 실제로 뒤처졌다면 어차피 (a)가 잡는다.

읽기 전용이다. 이 봇은 wiki/에 절대 쓰지 않는다 (AGENTS.md 참고).
"""
import glob
import json
import os
import re
from datetime import date, datetime, timedelta
from typing import Optional

from app.config import COMPILE_LOG_DIR, WIKI_DIR
from app.logger import logger

# wiki/log.md 머리말의 `> **마지막으로 ingest "완전히 끝난 날" 기준: 2026-09-11**`에서
# 날짜만 뽑는다. 문구 자체는 저쪽 프로젝트(wiki-AGENTS.md) 소유라 언제든 바뀔 수 있어서
# 통째로 매칭하지 않고 "기준: <날짜>"만 느슨하게 본다. 그래도 못 찾으면 감시를 포기하고
# 조용히 넘어간다 — 문구가 바뀌었다고 매일 오탐 경고를 보내는 것보다 낫다.
_CURSOR_RE = re.compile(r"기준:\s*(\d{4}-\d{2}-\d{2})")
_CURSOR_SCAN_LINES = 20
_MAX_ERROR_CHARS = 200


def _read_cursor_date() -> Optional[str]:
    """wiki/log.md의 ingest 커서 날짜(YYYY-MM-DD). 못 읽으면 None."""
    path = os.path.join(WIKI_DIR, "log.md")
    if not os.path.isfile(path):
        return None
    try:
        with open(path, "r", encoding="utf-8") as f:
            for _ in range(_CURSOR_SCAN_LINES):
                line = f.readline()
                if not line:
                    break
                match = _CURSOR_RE.search(line)
                if match:
                    return match.group(1)
    except OSError as e:
        logger.warning(f"[Wiki Health] log.md 읽기 실패: {e}")
    return None


def _latest_log_path(date_str: str) -> Optional[str]:
    """그 날짜의 compile 로그 중 가장 나중 것 (파일명이 YYYY-MM-DD_HHMM.log)."""
    if not os.path.isdir(COMPILE_LOG_DIR):
        return None
    paths = sorted(glob.glob(os.path.join(COMPILE_LOG_DIR, f"{date_str}_*.log")))
    return paths[-1] if paths else None


def _compile_run_problem(path: str) -> Optional[str]:
    """
    compile 로그 한 개를 보고 문제가 있으면 설명을, 정상이면 None을 돌려준다.

    포맷이 한 가지가 아니다 — cron이 `claude -p --output-format json`으로 남긴 JSON 한
    줄일 때도 있고, 사람이 손으로 돌려 평문 응답이 남을 때도 있고, 아예 중간에 끊겨
    시작 줄만 있을 때도 있다. 그래서 (1) 종료 줄이 있는지, (2) JSON이 있으면 is_error가
    무엇인지 순으로 관대하게 본다. 종료 코드는 보지 않는다 — 항상 0이라 쓸모가 없다.
    """
    try:
        with open(path, "r", encoding="utf-8") as f:
            text = f.read()
    except OSError as e:
        logger.warning(f"[Wiki Health] {path} 읽기 실패: {e}")
        return None

    if "종료:" not in text:
        return "실행이 끝나지 않고 중단됐습니다"

    for line in text.splitlines():
        if not line.startswith("{"):
            continue
        try:
            data = json.loads(line)
        except json.JSONDecodeError:
            continue
        if not isinstance(data, dict) or "is_error" not in data:
            continue
        if not data.get("is_error"):
            return None
        detail = str(data.get("result") or "").strip()[:_MAX_ERROR_CHARS]
        status = data.get("api_error_status")
        parts = ["오류로 끝났습니다"]
        if status:
            parts.append(f"(HTTP {status})")
        if detail:
            parts.append(f"— {detail}")
        return " ".join(parts)

    return None


def check_wiki_health(now: Optional[datetime] = None) -> Optional[str]:
    """
    문제가 있으면 사용자에게 보낼 안내 문구를, 정상이면 None을 돌려준다.
    판단은 전적으로 여기(코드)서 한다 — 시스템 이상 알림이라 LLM이 "말을 걸지 말지"
    고민할 대상이 아니다.
    """
    now = now or datetime.now()
    today_str = now.strftime("%Y-%m-%d")
    # 커서는 설계상 언제나 "오늘보다 과거인, 더 이상 안 바뀌는 날"만 가리키므로
    # 정상 상태의 기댓값은 어제다.
    expected_str = (now - timedelta(days=1)).strftime("%Y-%m-%d")

    cursor = _read_cursor_date()
    if cursor is None:
        return None  # 위키가 없거나 커서 문구가 바뀐 경우 — 감시 대상 없음

    problems = []
    if cursor < expected_str:
        days_behind = (date.fromisoformat(expected_str) - date.fromisoformat(cursor)).days
        problems.append(
            f"마지막 반영일이 {cursor}입니다 (정상이라면 {expected_str} — {days_behind}일 뒤처짐)."
        )

    log_path = _latest_log_path(today_str)
    if log_path:
        problem = _compile_run_problem(log_path)
        if problem:
            problems.append(f"오늘 compile 기록({os.path.basename(log_path)})이 {problem}.")

    if not problems:
        return None

    return (
        "⚠️ LLM Wiki 갱신에 문제가 있어 보입니다.\n\n"
        + "\n".join(f"• {p}" for p in problems)
        + "\n\n위키가 멈춰 있으면 제가 참고하는 프로필·일정·과거 기록이 낡은 채로 남습니다. "
        "볼트에서 compile을 한 번 직접 돌려보시는 게 좋겠습니다."
    )
