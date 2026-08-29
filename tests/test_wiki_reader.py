import os
import shutil

import pytest

from config import WIKI_DIR
from wiki_reader import (
    DEFAULT_SCHEDULE_CONTEXT,
    DEFAULT_WIKI_PROFILE,
    get_schedule_context,
    get_wiki_profile,
    read_wiki_page,
    search_wiki,
)


@pytest.fixture(autouse=True)
def _clean_wiki_dir():
    """conftest가 WIKI_DIR을 세션 전체에 걸쳐 임시 경로 하나로 고정해두므로,
    테스트끼리 서로 영향 안 주도록 매 테스트 전후로 비워준다."""
    if os.path.isdir(WIKI_DIR):
        shutil.rmtree(WIKI_DIR)
    yield
    if os.path.isdir(WIKI_DIR):
        shutil.rmtree(WIKI_DIR)


def _write(rel_path: str, content: str) -> None:
    full_path = os.path.join(WIKI_DIR, rel_path)
    os.makedirs(os.path.dirname(full_path), exist_ok=True)
    with open(full_path, "w", encoding="utf-8") as f:
        f.write(content)


def test_get_wiki_profile_returns_default_when_missing():
    assert get_wiki_profile() == DEFAULT_WIKI_PROFILE


def test_get_wiki_profile_reads_file_content():
    _write("나.md", "# 나\n- 평일 07:30 기상")

    assert get_wiki_profile() == "# 나\n- 평일 07:30 기상"


def test_search_wiki_returns_empty_when_dir_missing():
    assert search_wiki("한도레 잘 지내?") == []


def test_search_wiki_matches_filename_substring():
    _write("people/한도레.md", "- 2020-05 결혼")
    _write("people/민재혁.md", "- 10년지기 친구")

    results = search_wiki("어제 한도레 만났어")

    assert len(results) == 1
    assert results[0]["title"] == "한도레"
    assert results[0]["content"] == "- 2020-05 결혼"


def test_search_wiki_returns_empty_when_no_name_mentioned():
    _write("people/한도레.md", "- 2020-05 결혼")

    assert search_wiki("오늘 점심 뭐 먹지") == []


def test_search_wiki_excludes_meta_pages():
    _write("_index.md", "카탈로그")
    _write("나.md", "프로필")
    _write("log.md", "로그")

    # "나"는 아주 흔한 대명사라 거의 모든 문장에 부분 문자열로 등장하지만,
    # 나.md/_index.md/log.md는 검색 대상에서 제외되어야 한다.
    assert search_wiki("나 오늘 좀 피곤하다") == []


def test_search_wiki_respects_max_pages():
    for name in ["가", "나다", "라마", "바사"]:
        _write(f"people/{name}.md", f"content-{name}")

    results = search_wiki("가나다라마바사", max_pages=2)

    assert len(results) == 2


def test_search_wiki_truncates_long_pages():
    _write("people/한도레.md", "x" * 2000)

    results = search_wiki("한도레", max_chars_per_page=100)

    assert len(results[0]["content"]) == 100


def test_get_schedule_context_returns_default_when_missing():
    assert get_schedule_context() == DEFAULT_SCHEDULE_CONTEXT


def test_get_schedule_context_reads_both_files():
    _write("schedule/기념일.md", "- 04-05 (양력): 생일")
    _write("schedule/일정.md", "- 2026-08-22 (토): 친구 모임")

    result = get_schedule_context()

    assert "### 기념일" in result
    assert "- 04-05 (양력): 생일" in result
    assert "### 일정" in result
    assert "- 2026-08-22 (토): 친구 모임" in result


def test_get_schedule_context_handles_only_one_file_present():
    _write("schedule/기념일.md", "- 04-05 (양력): 생일")

    result = get_schedule_context()

    assert "### 기념일" in result
    assert "### 일정" not in result


def test_get_schedule_context_picks_up_new_files_without_code_changes():
    # 파일명을 하드코딩하지 않고 glob으로 찾으므로, wiki-AGENTS.md 쪽에 세 번째
    # 파일(예: 휴가.md)이 새로 생겨도 코드 수정 없이 자동으로 포함돼야 한다.
    _write("schedule/휴가.md", "- 2026-09-01 ~ 09-03: 여름 휴가")

    result = get_schedule_context()

    assert "### 휴가" in result
    assert "여름 휴가" in result


def test_get_schedule_context_excludes_index_file():
    _write("schedule/_index.md", "카탈로그")
    _write("schedule/기념일.md", "- 04-05 (양력): 생일")

    result = get_schedule_context()

    assert "### _index" not in result
    assert "카탈로그" not in result


def test_read_wiki_page_returns_none_when_missing():
    assert read_wiki_page("people/없는사람.md") is None


def test_read_wiki_page_reads_existing_page():
    _write("people/한도레.md", "- 2020-05 결혼")

    assert read_wiki_page("people/한도레.md") == "- 2020-05 결혼"


def test_read_wiki_page_rejects_path_traversal():
    with pytest.raises(ValueError):
        read_wiki_page("../../etc/passwd")
