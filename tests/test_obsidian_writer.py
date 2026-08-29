import os
import shutil

import pytest

from config import OBSIDIAN_VAULT_PATH
from obsidian_writer import read_daily_note

_DAILY_NOTES_DIR = os.path.join(OBSIDIAN_VAULT_PATH, "Daily Notes")


@pytest.fixture(autouse=True)
def _clean_daily_notes():
    """conftest가 OBSIDIAN_VAULT_PATH를 세션 전체에 걸쳐 임시 경로 하나로 고정해두므로,
    테스트끼리 서로 영향 안 주도록 매 테스트 전후로 Daily Notes/를 비워준다."""
    if os.path.isdir(_DAILY_NOTES_DIR):
        shutil.rmtree(_DAILY_NOTES_DIR)
    yield
    if os.path.isdir(_DAILY_NOTES_DIR):
        shutil.rmtree(_DAILY_NOTES_DIR)


def test_read_daily_note_returns_none_when_missing():
    assert read_daily_note("2026-08-15") is None


def test_read_daily_note_reads_existing_file():
    os.makedirs(_DAILY_NOTES_DIR, exist_ok=True)
    with open(os.path.join(_DAILY_NOTES_DIR, "2026-08-15.md"), "w", encoding="utf-8") as f:
        f.write("# 2026-08-15 일과 기록\n- 본가 방문")

    assert read_daily_note("2026-08-15") == "# 2026-08-15 일과 기록\n- 본가 방문"


@pytest.mark.parametrize("bad_date", ["../../etc/passwd", "2026-8-15", "not-a-date", ""])
def test_read_daily_note_rejects_malformed_date(bad_date):
    with pytest.raises(ValueError):
        read_daily_note(bad_date)
