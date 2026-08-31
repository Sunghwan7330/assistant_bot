"""
별도의 LLM Wiki 프로젝트가 raw/Daily Notes를 읽어 만들어내는 인물/장소/일 등의
지식베이스(wiki/*.md)를 이 봇이 참조하기 위한 모듈. 이 봇은 wiki/를 오직
읽기만 하고 절대 쓰지 않는다 — 유지/갱신은 전적으로 그 별도 프로젝트의 책임.

임베딩/벡터DB 없이 파일명 매칭만으로 검색한다: 위키 컨벤션상 페이지 파일명이
Obsidian [[링크]] 텍스트와 정확히 일치하므로, 사용자 메시지에 그 이름이 그대로
등장하는지만 보면 된다 (예: "정승구 잘 지내?" 안에 "정승구"라는 부분 문자열이
그대로 들어있음).
"""
import glob
import os
from typing import Any, Dict, List, Optional

from config import WIKI_DIR
from logger import logger

DEFAULT_WIKI_PROFILE = "(위키 프로필이 아직 없습니다. wiki/나.md가 생성되면 자동으로 반영됩니다.)"
DEFAULT_SCHEDULE_CONTEXT = "(등록된 일정/기념일이 없습니다.)"

# 검색 대상에서 제외하는 카탈로그/메타 페이지. 개별 인물/장소/일 페이지만 검색한다.
_EXCLUDED_FILENAMES = {"_index.md", "index.md", "log.md", "나.md"}


def get_wiki_profile() -> str:
    """
    wiki/나.md ("살아있는 자기 프로필")를 그대로 반환한다. prompts/user_profile.md를
    대체하는 자리 — 정적 템플릿 대신 위키가 계속 갱신하는 실제 프로필을 쓴다.
    """
    path = os.path.join(WIKI_DIR, "나.md")
    if not os.path.exists(path):
        return DEFAULT_WIKI_PROFILE
    try:
        with open(path, "r", encoding="utf-8") as f:
            return f.read().strip()
    except OSError as e:
        logger.warning(f"[Wiki] 나.md 읽기 실패: {e}")
        return DEFAULT_WIKI_PROFILE


def get_schedule_context() -> str:
    """
    wiki/schedule/ 아래의 .md 파일(기념일.md, 일정.md 등)을 전부 그대로 반환한다.
    파일명을 하드코딩하지 않고 glob으로 찾는다 — wiki-AGENTS.md가 바뀌어 세 번째
    파일이 추가되거나 이름이 바뀌어도 코드 수정 없이 따라간다. 파일명 자체가 이미
    한글 라벨이라 별도 매핑도 필요 없다. 날짜 파싱도 하지 않는다 — wiki-AGENTS.md
    설계대로 자연어 원문을 그대로 넘겨서 LLM이 오늘/가까운 날짜에 해당하는 항목이
    있는지 스스로 판단하게 한다. 능동형 체크인이 먼저 말을 걸 때 참고하는 자리.
    """
    schedule_dir = os.path.join(WIKI_DIR, "schedule")
    if not os.path.isdir(schedule_dir):
        return DEFAULT_SCHEDULE_CONTEXT

    sections = []
    for path in sorted(glob.glob(os.path.join(schedule_dir, "*.md"))):
        filename = os.path.basename(path)
        if filename in _EXCLUDED_FILENAMES:
            continue
        label = filename[:-3]  # ".md" 제거
        try:
            with open(path, "r", encoding="utf-8") as f:
                content = f.read().strip()
        except OSError as e:
            logger.warning(f"[Wiki] {path} 읽기 실패: {e}")
            continue
        if content:
            sections.append(f"### {label}\n{content}")

    return "\n\n".join(sections) if sections else DEFAULT_SCHEDULE_CONTEXT


def read_wiki_page(relative_path: str) -> Optional[str]:
    """
    WIKI_DIR 기준 상대경로(예: "people/정승구.md")로 특정 위키 페이지를 읽어서
    반환한다. LLM이 tool call 인자로 넘기는 값이라 WIKI_DIR 밖으로 못 벗어나게
    막는다 ("../../"류 경로 탈출 방지) — realpath로 풀어서 WIKI_DIR 하위인지
    확인. 파일이 없으면 None.
    """
    candidate = os.path.realpath(os.path.join(WIKI_DIR, relative_path))
    wiki_root = os.path.realpath(WIKI_DIR)
    if os.path.commonpath([candidate, wiki_root]) != wiki_root:
        raise ValueError(f"wiki 폴더 밖의 경로는 읽을 수 없습니다: {relative_path}")

    if not os.path.isfile(candidate):
        return None
    try:
        with open(candidate, "r", encoding="utf-8") as f:
            return f.read()
    except OSError as e:
        logger.warning(f"[Wiki] {candidate} 읽기 실패: {e}")
        return None


def search_wiki(query: str, max_pages: int = 10, max_chars_per_page: int = 800) -> List[Dict[str, Any]]:
    """
    query 문자열에 파일명이 포함되는 wiki 페이지를 찾아 반환한다.
    max_pages 기본값은 10 — 위키에 이미 7인 규모의 회사 동료 그룹처럼 한
    메시지에서 같이 언급될 수 있는 인물 그룹이 있어서, 더 작은 값이면 glob
    순서(파일시스템 의존)에 따라 그중 일부가 비결정적으로 잘려나갈 수 있다.
    페이지당 max_chars_per_page로 이미 잘라 넣으므로 이 정도로 올려도
    프롬프트 크기 부담은 크지 않다. 그래도 다 못 담는 경우를 대비한 진짜
    안전망은 프롬프트 쪽 지시(process_message.md) — 컨텍스트에 없는 대상은
    LLM이 read_wiki_page 도구로 직접 보충하도록 한다.
    """
    if not query or not os.path.isdir(WIKI_DIR):
        return []

    matched_paths = []
    for path in glob.glob(os.path.join(WIKI_DIR, "**", "*.md"), recursive=True):
        filename = os.path.basename(path)
        if filename in _EXCLUDED_FILENAMES:
            continue
        title = filename[:-3]  # ".md" 제거
        if title and title in query:
            matched_paths.append((title, path))

    results = []
    for title, path in matched_paths[:max_pages]:
        try:
            with open(path, "r", encoding="utf-8") as f:
                content = f.read().strip()
        except OSError as e:
            logger.warning(f"[Wiki] {path} 읽기 실패: {e}")
            continue
        results.append({"title": title, "content": content[:max_chars_per_page]})

    return results
