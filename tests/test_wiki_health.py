import json
import os
import shutil
from datetime import datetime

import pytest

from app.config import COMPILE_LOG_DIR, WIKI_DIR
from app.wiki_health import check_wiki_health

_NOW = datetime(2026, 9, 12, 9, 5)  # 커서 기댓값은 어제(2026-09-11)


@pytest.fixture(autouse=True)
def _clean_dirs():
    for d in (WIKI_DIR, COMPILE_LOG_DIR):
        if os.path.isdir(d):
            shutil.rmtree(d)
    yield
    for d in (WIKI_DIR, COMPILE_LOG_DIR):
        if os.path.isdir(d):
            shutil.rmtree(d)


def _write_cursor(date_str: str) -> None:
    os.makedirs(WIKI_DIR, exist_ok=True)
    with open(os.path.join(WIKI_DIR, "log.md"), "w", encoding="utf-8") as f:
        f.write(
            "# 위키 로그\n\n"
            f'> **마지막으로 ingest "완전히 끝난 날" 기준: {date_str}** (raw 기준. 이 날짜는...)\n'
        )


def _write_log(name: str, body: str) -> None:
    os.makedirs(COMPILE_LOG_DIR, exist_ok=True)
    with open(os.path.join(COMPILE_LOG_DIR, name), "w", encoding="utf-8") as f:
        f.write(body)


def _cron_log(is_error: bool, **extra) -> str:
    payload = {"is_error": is_error, "subtype": "success", **extra}
    return (
        "=== compile 시작: 2026-09-12 02:00:01 KST ===\n"
        + json.dumps(payload)
        + "\n=== compile 종료: 2026-09-12 02:01:59 KST (exit code: 0) ===\n"
    )


def test_silent_when_wiki_is_absent():
    # 위키가 없는 환경(클론 직후 등)에선 감시 대상 자체가 없다.
    assert check_wiki_health(_NOW) is None


def test_silent_when_cursor_is_up_to_date_and_compile_succeeded():
    _write_cursor("2026-09-11")
    _write_log("2026-09-12_0200.log", _cron_log(is_error=False))

    assert check_wiki_health(_NOW) is None


def test_silent_when_cursor_line_wording_changed():
    # 커서 문구는 별도 프로젝트(wiki-AGENTS.md) 소유라 언제든 바뀔 수 있다.
    # 못 읽게 됐다고 매일 오탐 경고를 보내느니 조용히 감시를 포기한다.
    os.makedirs(WIKI_DIR, exist_ok=True)
    with open(os.path.join(WIKI_DIR, "log.md"), "w", encoding="utf-8") as f:
        f.write("# 위키 로그\n\n> 최근 반영 완료 지점은 2026-09-01 입니다\n")

    assert check_wiki_health(_NOW) is None


def test_reports_stale_cursor():
    _write_cursor("2026-09-09")

    message = check_wiki_health(_NOW)

    assert "2026-09-09" in message
    assert "2일 뒤처짐" in message


def test_reports_failed_compile_even_when_cursor_looks_fine():
    # 2026-09-12 실사례: 커서는 9/11까지 전진시켜 놓고 그 뒤 작업 중 429로 끊겨서,
    # 커서만 보면 멀쩡해 보였다. exit code도 0이라 cron은 성공으로 끝났다.
    _write_cursor("2026-09-11")
    _write_log(
        "2026-09-12_0200.log",
        _cron_log(
            is_error=True,
            api_error_status=429,
            result="You've hit your session limit · resets 6:10am (Asia/Seoul)",
        ),
    )

    message = check_wiki_health(_NOW)

    assert "429" in message
    assert "session limit" in message
    assert "2026-09-12_0200.log" in message


def test_reports_interrupted_run_with_no_end_marker():
    _write_cursor("2026-09-11")
    _write_log("2026-09-12_0200.log", "=== compile 시작: 2026-09-12 02:00:01 KST ===\n")

    assert "중단됐습니다" in check_wiki_health(_NOW)


def test_accepts_plain_text_log_without_json():
    # 사람이 손으로 돌리면 JSON 대신 평문 응답이 남는다 — 끝까지 실행됐으면 정상이다.
    _write_cursor("2026-09-11")
    _write_log(
        "2026-09-12_0200.log",
        "=== compile 시작: 2026-09-12 02:00:01 KST ===\n"
        "compile 완료했습니다. 커서: 2026-09-10 → 2026-09-11\n"
        "=== compile 종료: 2026-09-12 02:02:48 KST (exit code: 0) ===\n",
    )

    assert check_wiki_health(_NOW) is None


def test_uses_latest_log_of_the_day():
    _write_cursor("2026-09-11")
    _write_log("2026-09-12_0200.log", _cron_log(is_error=True, api_error_status=429))
    _write_log("2026-09-12_0930.log", _cron_log(is_error=False))  # 나중에 수동으로 다시 돌려 성공

    assert check_wiki_health(_NOW) is None


def test_ignores_logs_from_other_days():
    # 어제 실패한 로그로 오늘 다시 경고하지 않는다. 위키가 실제로 뒤처졌다면 커서가 잡는다.
    _write_cursor("2026-09-11")
    _write_log("2026-09-11_0200.log", _cron_log(is_error=True, api_error_status=429))

    assert check_wiki_health(_NOW) is None


def test_reports_both_problems_together():
    _write_cursor("2026-09-08")
    _write_log("2026-09-12_0200.log", _cron_log(is_error=True, api_error_status=429))

    message = check_wiki_health(_NOW)

    assert "2026-09-08" in message
    assert "429" in message
    assert message.count("•") == 2
