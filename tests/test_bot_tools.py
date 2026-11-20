import logging
import os
import shutil

import pytest

from app.config import OBSIDIAN_VAULT_PATH, WIKI_DIR
from app.bot_tools import TOOL_SPECS, execute_tool

_DAILY_NOTES_DIR = os.path.join(OBSIDIAN_VAULT_PATH, "Daily Notes")


@pytest.fixture(autouse=True)
def _clean_dirs():
    for d in (_DAILY_NOTES_DIR, WIKI_DIR):
        if os.path.isdir(d):
            shutil.rmtree(d)
    yield
    for d in (_DAILY_NOTES_DIR, WIKI_DIR):
        if os.path.isdir(d):
            shutil.rmtree(d)


def test_tool_specs_have_expected_names():
    names = {t["name"] for t in TOOL_SPECS}
    assert names == {"read_daily_note", "read_wiki_page", "search_memory", "grep_records", "read_record", "list_records"}


def test_execute_tool_read_daily_note_success():
    os.makedirs(_DAILY_NOTES_DIR, exist_ok=True)
    with open(os.path.join(_DAILY_NOTES_DIR, "2026-08-15.md"), "w", encoding="utf-8") as f:
        f.write("- 본가 방문")

    result = execute_tool("read_daily_note", {"date": "2026-08-15"})

    assert result == "- 본가 방문"


def test_execute_tool_read_daily_note_missing_returns_friendly_text():
    result = execute_tool("read_daily_note", {"date": "2026-08-15"})

    assert "2026-08-15" in result
    assert "없습니다" in result


def test_execute_tool_read_daily_note_bad_date_does_not_raise():
    # execute_tool은 절대 예외를 밖으로 던지면 안 된다 — tool-use 루프가 죽으면 안 되므로.
    result = execute_tool("read_daily_note", {"date": "not-a-date"})

    assert "오류" in result


def test_execute_tool_read_wiki_page_success():
    os.makedirs(os.path.join(WIKI_DIR, "people"), exist_ok=True)
    with open(os.path.join(WIKI_DIR, "people", "정승구.md"), "w", encoding="utf-8") as f:
        f.write("- 2021-12 결혼")

    result = execute_tool("read_wiki_page", {"path": "people/정승구.md"})

    assert result == "- 2021-12 결혼"


def test_execute_tool_read_wiki_page_missing_returns_friendly_text():
    result = execute_tool("read_wiki_page", {"path": "people/없는사람.md"})

    assert "없습니다" in result


def test_execute_tool_read_wiki_page_traversal_does_not_raise():
    result = execute_tool("read_wiki_page", {"path": "../../etc/passwd"})

    assert "오류" in result


def test_execute_tool_unknown_name_does_not_raise():
    result = execute_tool("delete_everything", {})

    assert "알 수 없는" in result


def _write_wiki(rel_path: str, content: str) -> None:
    full_path = os.path.join(WIKI_DIR, rel_path)
    os.makedirs(os.path.dirname(full_path), exist_ok=True)
    with open(full_path, "w", encoding="utf-8") as f:
        f.write(content)


def _write_note(date_str: str, content: str) -> None:
    os.makedirs(_DAILY_NOTES_DIR, exist_ok=True)
    with open(os.path.join(_DAILY_NOTES_DIR, f"{date_str}.md"), "w", encoding="utf-8") as f:
        f.write(content)


def test_search_memory_prefers_wiki_when_it_has_hits():
    # 위키에 걸리면 일기는 아예 안 본다 — 위키가 이미 집계된 정보라서.
    _write_wiki("places/천미향.md", "- 회사 근처 중식당 (탕볶밥).")
    _write_note("2026-09-10", "- **장소**: [[천미향]]")

    result = execute_tool("search_memory", {"keyword": "천미향"})

    assert "[위키]" in result
    assert "중식당" in result
    assert "[일기]" not in result


def test_search_memory_falls_back_to_daily_notes_when_wiki_has_no_hits():
    # 위키는 새벽 compile 기준이라 최근 일이 아직 없다 — 그 구멍을 일기가 메운다.
    _write_wiki("places/천미향.md", "- 회사 근처 중식당 (탕볶밥).")
    _write_note("2026-09-12", "- 저녁으로 비빔면을 먹음")

    result = execute_tool("search_memory", {"keyword": "비빔면"})

    assert "[일기] 2026-09-12" in result
    assert "비빔면" in result
    assert "위키에선 찾은 게 없어" in result


def test_search_memory_reports_when_nothing_found_anywhere():
    _write_wiki("places/천미향.md", "- 회사 근처 중식당")

    result = execute_tool("search_memory", {"keyword": "스카이다이빙"})

    assert "찾지 못했습니다" in result


def test_search_memory_rejects_blank_keyword():
    result = execute_tool("search_memory", {"keyword": "  "})

    assert "키워드가 비어 있습니다" in result


def test_search_memory_missing_argument_does_not_raise():
    # execute_tool은 어떤 경우에도 예외를 밖으로 던지면 안 된다 (tool-use 루프가 끊긴다).
    result = execute_tool("search_memory", {})

    assert "오류가 발생했습니다" in result


# ---------------------------------------------------------------------------
# 도구 호출 로깅 — 프롬프트 밖에서는 보이지 않는 tool-use를 관측 가능하게
# ---------------------------------------------------------------------------

def test_execute_tool_logs_call_and_result(caplog):
    os.makedirs(_DAILY_NOTES_DIR, exist_ok=True)
    with open(os.path.join(_DAILY_NOTES_DIR, "2026-08-15.md"), "w", encoding="utf-8") as f:
        f.write("- 본가 방문")

    with caplog.at_level(logging.INFO, logger="telegram_assistant"):
        execute_tool("read_daily_note", {"date": "2026-08-15"})

    assert any("[Tool] read_daily_note" in r.message and "본가 방문" in r.message for r in caplog.records)


def test_execute_tool_logs_failures_too(caplog):
    # 도구가 아무것도 못 찾은 것도 관측 대상이다 — 검색 키워드 지시를 고쳤을 때
    # 효과가 있었는지 판정하려면 "못 찾음"이 로그에 남아야 한다.
    with caplog.at_level(logging.INFO, logger="telegram_assistant"):
        execute_tool("read_daily_note", {"date": "2026-08-15"})

    assert any("[Tool] read_daily_note" in r.message for r in caplog.records)


def test_execute_tool_log_truncates_long_results(caplog):
    os.makedirs(_DAILY_NOTES_DIR, exist_ok=True)
    with open(os.path.join(_DAILY_NOTES_DIR, "2026-08-15.md"), "w", encoding="utf-8") as f:
        f.write("가" * 5000)

    with caplog.at_level(logging.INFO, logger="telegram_assistant"):
        execute_tool("read_daily_note", {"date": "2026-08-15"})

    tool_logs = [r.message for r in caplog.records if "[Tool]" in r.message]
    assert tool_logs and len(tool_logs[0]) < 400  # 일기 전문이 로그를 덮지 않는다
