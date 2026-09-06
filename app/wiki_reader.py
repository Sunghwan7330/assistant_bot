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

from app.config import WIKI_DIR
from app.logger import logger

DEFAULT_WIKI_PROFILE = "(위키 프로필이 아직 없습니다. wiki/나.md가 생성되면 자동으로 반영됩니다.)"
DEFAULT_SCHEDULE_CONTEXT = "(등록된 일정/기념일이 없습니다.)"

# 파일명 매칭(search_wiki) 대상에서 제외하는 카탈로그/메타 페이지. 개별 인물/장소/일
# 페이지만 검색한다.
_EXCLUDED_FILENAMES = {"_index.md", "index.md", "log.md", "나.md"}

# 내용 검색(search_wiki_content) 대상에서 제외하는 파일. _EXCLUDED_FILENAMES와 목적이
# 정반대라 일부러 따로 둔다 — 파일명 매칭에선 쓸모없던 _index.md/index.md가 내용
# 검색에선 오히려 제일 값어치 있는 파일이다 (places/_index.md 한 장에 장소 9곳 +
# 1회성 "관찰 후보" 10곳이 날짜·메뉴·동석자까지 한 줄씩 요약돼 있다).
#  - log.md: ingest 연대기라 위키 전체의 1/3 크기이고 거의 모든 키워드가 여러 번
#    걸린다. 사용자 질문에 답하는 데 쓸모 있는 내용은 이미 엔티티 페이지에 정리돼
#    있으므로 노이즈만 된다.
#  - 나.md: get_wiki_profile()로 이미 모든 프롬프트에 통째로 들어가 있어 중복이다.
_CONTENT_SEARCH_EXCLUDED = {"log.md", "나.md"}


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


def _snippets(line: str, needle: str, context_chars: int, limit: int) -> List[str]:
    """
    매칭된 줄에서 키워드 주변만 잘라낸다. index.md의 "현황" 문단처럼 줄바꿈 없이
    이어 쓴 연대기는 한 줄이 5천 자를 넘어서, 줄 전체를 그대로 돌려주면 매칭 하나가
    프롬프트를 통째로 잡아먹는다. 잘린 쪽엔 …를 붙여 이어지는 내용이 있음을 알린다.

    한 줄에 키워드가 여러 번 나오면 최대 limit개의 창을 돌려주되 **뒤쪽(나중) 것부터**
    고른다. 그런 초장문 줄은 하나같이 시간순으로 덧붙여 쓴 연대기라 뒤가 최신이고,
    사용자가 "지난번에"라고 물을 때 궁금한 것도 최신 쪽이다. 앞에서 한 건만 뽑던
    때는 `드라마`를 검색하면 9/7 "시즌1 시청 중(6화)"만 나오고 9/9 완결 시청은
    묻혔다. 창이 서로 겹치면 같은 텍스트를 두 번 보내지 않도록 하나로 합친다.
    """
    text = line.strip()
    if len(text) <= context_chars * 2:
        return [text]

    lowered = text.lower()
    positions = []
    idx = lowered.find(needle)
    while idx != -1:
        positions.append(idx)
        idx = lowered.find(needle, idx + len(needle))

    if not positions:  # 이론상 도달 불가(호출 전에 이미 매칭 확인). 방어적으로 앞부분만.
        return [text[:context_chars * 2] + "…"]

    windows = []
    for pos in positions[-max(limit, 1):]:
        start = max(0, pos - context_chars)
        end = min(len(text), pos + len(needle) + context_chars)
        if windows and start <= windows[-1][1]:
            windows[-1] = (windows[-1][0], max(windows[-1][1], end))
        else:
            windows.append((start, end))

    return [
        ("…" if start > 0 else "") + text[start:end] + ("…" if end < len(text) else "")
        for start, end in windows
    ]


def _first_content_line(lines: List[str]) -> str:
    """
    YAML frontmatter와 제목(#) 줄을 건너뛴 첫 실질 내용 줄. 페이지 제목만 키워드와
    일치했을 때 "그래서 이 페이지가 뭔데"를 한 줄로 보여주는 용도.
    """
    in_frontmatter = False
    for i, raw in enumerate(lines):
        line = raw.strip()
        if i == 0 and line == "---":
            in_frontmatter = True
            continue
        if in_frontmatter:
            if line == "---":
                in_frontmatter = False
            continue
        if line and not line.startswith("#"):
            return line
    return ""


def search_wiki_content(
    keyword: str,
    max_results: int = 20,
    max_per_page: int = 3,
    context_chars: int = 150,
) -> List[Dict[str, Any]]:
    """
    위키 페이지들의 *내용*을 키워드로 훑어서 매칭된 줄을 돌려준다.
    파일명만 보는 search_wiki()와 달리, 사용자가 대상의 이름을 모를 때
    ("지난번에 간 그 식당") 쓰기 위한 검색이다.

    페이지 제목(파일명)과 본문 양쪽을 본다. 임베딩 없이 단순 부분 문자열 매칭
    (대소문자 무시)인데, 위키가 이미 엔티티별로
    집계돼 있어서 이걸로 충분하다 — "천미향"이면 places/천미향.md 한 장에 방문
    이력이 다 모여 있다. 한국어 조사는 포함 관계라 "천미향"이 "천미향에서"도 잡지만
    어미 변화("먹음" vs "먹었다")는 못 잡으므로, 호출하는 쪽(LLM)이 키워드를 명사로
    뽑아야 한다 — bot_tools.TOOL_SPECS의 설명에 그렇게 지시해뒀다.

    한 페이지가 결과를 독점하지 않도록 max_per_page로 페이지당 상한을 두고, 전체는
    max_results에서 끊는다. 정렬은 경로 사전순 — glob 순서는 파일시스템에 따라 달라져
    같은 질문에 다른 결과가 나올 수 있어서다.
    """
    if not keyword or not os.path.isdir(WIKI_DIR):
        return []

    needle = keyword.strip().lower()
    if not needle:
        return []

    results: List[Dict[str, Any]] = []
    for path in sorted(glob.glob(os.path.join(WIKI_DIR, "**", "*.md"), recursive=True)):
        if os.path.basename(path) in _CONTENT_SEARCH_EXCLUDED:
            continue
        try:
            with open(path, "r", encoding="utf-8") as f:
                lines = f.read().splitlines()
        except OSError as e:
            logger.warning(f"[Wiki] {path} 읽기 실패: {e}")
            continue

        rel_path = os.path.relpath(path, WIKI_DIR)
        page_hits = 0

        # 파일명(=페이지 제목)도 매칭 대상이다. 실제 볼트는 모든 페이지가 "# 제목"으로
        # 시작해서 본문 검색만으로도 대개 걸리지만, 그건 이 봇이 소유하지 않은 위키
        # 쪽 컨벤션이라 기대면 안 된다 — 본문이 자기 이름을 한 번도 안 쓰는 페이지가
        # 생기는 순간 "천미향"으로 places/천미향.md를 못 찾는 사태가 된다.
        title = os.path.basename(path)[:-3]
        if needle in title.lower():
            results.append({
                "path": rel_path,
                "line": f"(페이지 제목 일치) {_first_content_line(lines)}".strip(),
            })
            page_hits += 1

        for line in lines:
            if needle not in line.lower():
                continue
            for snippet in _snippets(line, needle, context_chars, max_per_page - page_hits):
                results.append({"path": rel_path, "line": snippet})
                page_hits += 1
                if page_hits >= max_per_page or len(results) >= max_results:
                    break
            if page_hits >= max_per_page or len(results) >= max_results:
                break
        if len(results) >= max_results:
            break

    return results
