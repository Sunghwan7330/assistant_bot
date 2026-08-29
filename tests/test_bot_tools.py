import os
import shutil

import pytest

from config import OBSIDIAN_VAULT_PATH, WIKI_DIR
from bot_tools import TOOL_SPECS, execute_tool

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
    assert names == {"read_daily_note", "read_wiki_page"}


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
