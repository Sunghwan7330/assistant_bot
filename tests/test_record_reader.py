import os
import shutil

import pytest

from app import record_reader
from app.bot_tools import execute_tool
from app.config import OBSIDIAN_VAULT_PATH, WIKI_DIR

_NOTES = os.path.join(OBSIDIAN_VAULT_PATH, "Daily Notes")
_RAW = os.path.join(OBSIDIAN_VAULT_PATH, "raw")


def _write(path, text):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "w", encoding="utf-8") as f:
        f.write(text)


@pytest.fixture(autouse=True)
def vault():
    for d in (_NOTES, _RAW, WIKI_DIR):
        shutil.rmtree(d, ignore_errors=True)
    _write(os.path.join(WIKI_DIR, "health", "운동.md"), "# 운동\n- 11/26 스쿼트 25회 6세트\n- 9/7 데드리프트\n")
    _write(os.path.join(WIKI_DIR, "log.md"), "- 스쿼트 ingest 기록\n")
    _write(os.path.join(_NOTES, "2026-11-01.md"), "스쿼트 예전\n")
    _write(os.path.join(_NOTES, "2026-11-26.md"), "저녁 후 스쿼트\n")
    _write(os.path.join(_RAW, "2026-11-26.md"), "[23:17:37] [USER] 스쿼트 25회 6셋트\n")
    _write(os.path.join(OBSIDIAN_VAULT_PATH, "AGENTS.md"), "비밀 지침 스쿼트\n")
    yield
    for d in (_NOTES, _RAW, WIKI_DIR):
        shutil.rmtree(d, ignore_errors=True)
    os.remove(os.path.join(OBSIDIAN_VAULT_PATH, "AGENTS.md"))


def test_grep_finds_lines_with_paths_and_skips_log_md():
    out = record_reader.grep_records("스쿼트", "wiki")
    assert "wiki/health/운동.md:2: - 11/26 스쿼트 25회 6세트" in out
    assert "log.md" not in out  # 위키 갱신 이력은 재료가 아니다


def test_grep_supports_alternation_and_falls_back_to_literal_on_bad_regex():
    assert "데드리프트" in record_reader.grep_records("데드리프트|풀업", "wiki/health")
    assert "맞는 줄이 없습니다" in record_reader.grep_records("[스쿼트", "wiki")  # 깨진 정규식 → 글자 그대로


def test_grep_lists_dated_files_newest_first():
    out = record_reader.grep_records("스쿼트", "Daily Notes")
    assert out.index("2026-11-26") < out.index("2026-11-01")


@pytest.mark.parametrize("path", ["..", "wiki/../../", "wiki/../AGENTS.md", "AGENTS.md", "/etc/passwd",
                                  "imports", "Daily Notes/../AGENTS.md", "wiki/log.md"])
def test_paths_outside_the_three_folders_are_refused(path):
    assert record_reader.resolve(path) is None
    assert "비밀" not in record_reader.read_record(path)
    assert "비밀" not in record_reader.grep_records("비밀", path)


def test_read_record_numbers_lines_and_pages():
    out = record_reader.read_record("wiki/health/운동.md")
    assert out.startswith("[wiki/health/운동.md]") and "2: - 11/26 스쿼트" in out
    out = record_reader.read_record("wiki/health/운동.md", start_line=3)
    assert "3: - 9/7 데드리프트" in out and "11/26" not in out


def test_read_record_on_folder_or_missing_file_says_so():
    assert "폴더" in record_reader.read_record("wiki/health")
    assert "없습니다" in record_reader.read_record("Daily Notes/2020-01-01.md")


def test_list_records_shows_folders_and_hides_log_md():
    out = record_reader.list_records("wiki")
    assert "health/" in out and "log.md" not in out


def test_tools_are_wired_through_execute_tool():
    assert "11/26" in execute_tool("grep_records", {"pattern": "스쿼트", "path": "wiki"})
    assert "11/26" in execute_tool("read_record", {"path": "wiki/health/운동.md"})
    assert "운동.md" in execute_tool("list_records", {"path": "wiki/health"})
    assert "스쿼트" in execute_tool("grep_records", {"pattern": "스쿼트"})  # path 기본값 wiki


def test_grep_keeps_the_latest_lines_of_a_long_file():
    # 위키는 날짜순으로 덧붙여진다 — 잘라야 한다면 오래된 앞쪽을 자른다.
    lines = [f"- 11/{d:02d} 스쿼트" for d in range(1, 27)]
    _write(os.path.join(WIKI_DIR, "health", "운동.md"), "\n".join(lines) + "\n")
    out = record_reader.grep_records("스쿼트", "wiki/health")
    assert "11/26" in out and "11/01" not in out
    assert out.count("\n") == record_reader.MAX_MATCHES_PER_FILE
    assert "뒤쪽(최근) 줄 우선" in out
