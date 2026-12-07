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
import re
from datetime import date, datetime, timedelta
from typing import Any, Dict, List, Optional

from app.config import WIKI_DIR
from app.file_utils import read_text_file
from app.logger import logger

# 음력 → 양력 변환. 없으면 음력 항목만 조용히 건너뛴다 — 이 패키지 하나가 없다고
# 체크인 전체가 죽을 이유는 없고, 양력 기념일은 그대로 계산된다.
try:
    from korean_lunar_calendar import KoreanLunarCalendar
except ImportError:  # pragma: no cover - 의존성이 설치된 환경에서는 타지 않는다
    KoreanLunarCalendar = None

# 위키 파일을 못 읽었을 때 로그에 붙는 접두어.
_LOG = "[Wiki]"

DEFAULT_WIKI_PROFILE = "(위키 프로필이 아직 없습니다. wiki/나.md가 생성되면 자동으로 반영됩니다.)"
DEFAULT_SCHEDULE_CONTEXT = "(등록된 일정/기념일이 없습니다.)"

# 며칠 앞까지를 "가까운 일정"으로 볼지. 봇이 먼저 꺼내도 어색하지 않은 범위이면서,
# 실제 사고가 났던 거리(2026-08-26에 물어본 8/31 생신 = D-5)를 덮는 값.
UPCOMING_HORIZON_DAYS = 7
NO_UPCOMING_OCCASIONS = "(가까운 기념일·일정이 없습니다.)"
# 한 항목에서 프롬프트로 넘길 설명 길이. 기념일 줄에는 근거·주의사항이 길게 붙어 있다.
_OCCASION_DESC_CHARS = 90

# schedule/*.md 한 줄을 해석하는 두 패턴. 형식은 위키 쪽(wiki-AGENTS.md) 소유라
# 느슨하게 읽는다 — 해석 안 되는 줄은 조용히 건너뛰고, 형식이 바뀌어도 이 모듈이
# 예외로 죽지 않는다. 실제 파일에는 `- 11-23: ...`처럼 (양력) 표기가 빠진 줄도 있어서
# 달력 표기는 선택값으로 두고 없으면 양력으로 본다.
_RECURRING_HEAD = re.compile(r"\**\s*(\d{1,2})-(\d{1,2})\s*\**\s*(?:\((양력|음력)\))?\s*\**\s*:\s*")
_ONEOFF_LINE = re.compile(r"^\s*-\s*(\d{4})-(\d{1,2})-(\d{1,2})\b[^:]*:\s*(.+)$")
# 여러 날에 걸친 일정(휴가·출장 등): `- 2026-11-30 (월) ~ 2026-12-04 (금): 연차 휴가`.
# 끝 날짜의 연도는 생략 가능(`~ 12-04`). _ONEOFF_LINE보다 먼저 본다 — 그쪽은 시작일만
# 읽으므로, 기간 일정이 시작일 다음 날부터 목록에서 사라져 2026-12-03 체크인이 휴가
# 기간을 추측하다 "연차 마지막 날"이라고 하루 일찍 말했다.
_RANGE_LINE = re.compile(
    r"^\s*-\s*(\d{4})-(\d{1,2})-(\d{1,2})\b[^:~]*~\s*(?:(\d{4})-)?(\d{1,2})-(\d{1,2})\b[^:]*:\s*(.+)$"
)
_WEEKDAYS = ["월", "화", "수", "목", "금", "토", "일"]

# 한 줄에 반복 기념일이 여러 개 이어 붙어 있을 때 항목을 가르는 구분자.
# 기념일.md는 한 줄 한 항목이 원칙이지만 실제 파일에는 가운뎃점으로 이어 쓴 줄이 있다:
#   `- 11-10 (양력): [[김성훈]] 생일 · 10-19 (양력): [[정수민]] 생일 · 08-08 (양력): [[허환]] 생일`
# 나누지 않으면 두 가지가 동시에 깨진다. (1) 뒤쪽 두 생일은 영영 잡히지 않는다
# (실측: 2026-10-19 당일에도 "가까운 기념일 없음"이었다). (2) 더 나쁜 쪽은 앞쪽 항목의
# 설명에 "10-19 (양력):"이 그대로 남는다는 것이다 — 계산된 D-2 라벨 옆에 계산되지 않은
# 날짜 두 개를 같이 넘기는 꼴이라, 날짜 계산을 프롬프트에서 없애려고 만든 이 함수가
# 오히려 LLM에게 날짜 계산거리를 되돌려준다 (음력 8/30 오답과 같은 구조).
_ENTRY_SEPARATORS = "·;,"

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
    content = read_text_file(os.path.join(WIKI_DIR, "나.md"), _LOG)
    return content.strip() if content else DEFAULT_WIKI_PROFILE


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
        content = read_text_file(path, _LOG)
        if content and content.strip():
            label = filename[:-3]  # ".md" 제거
            sections.append(f"### {label}\n{content.strip()}")

    return "\n\n".join(sections) if sections else DEFAULT_SCHEDULE_CONTEXT


def _lunar_to_solar(year: int, month: int, day: int) -> Optional[date]:
    """음력 연월일의 그 해 양력 날짜. 변환기가 없거나 실패하면 None."""
    if KoreanLunarCalendar is None:
        return None
    try:
        calendar = KoreanLunarCalendar()
        calendar.setLunarDate(year, month, day, False)  # False = 평달(윤달 아님)
        iso = calendar.SolarIsoFormat()
        return datetime.strptime(iso, "%Y-%m-%d").date() if iso else None
    except Exception:
        return None


def _next_occurrence(month: int, day: int, calendar_kind: str, today: date) -> Optional[date]:
    """
    매년 반복되는 날짜(생일/기일)의 '오늘 이후 가장 가까운' 양력 날짜.

    후보 연도를 작년부터 훑는 이유는 음력 때문이다 — 음력 12-12는 양력으로 이듬해
    1월이라, 올해 연도만 넣어보면 지금 눈앞에 다가온 그 날짜를 놓친다.
    """
    candidates = []
    for year in (today.year - 1, today.year, today.year + 1):
        if calendar_kind == "음력":
            solar = _lunar_to_solar(year, month, day)
        else:
            try:
                solar = date(year, month, day)
            except ValueError:  # 2/30 같은 오기, 혹은 평년의 2/29
                solar = None
        if solar and solar >= today:
            candidates.append(solar)
    return min(candidates) if candidates else None


def _split_recurring_entries(line: str) -> List[Dict[str, Any]]:
    """
    `- MM-DD (양력/음력): 설명` 줄을 (월, 일, 달력, 설명) 항목 목록으로. 보통 한 줄에
    하나지만 구분자로 여러 개를 이어 쓴 줄도 전부 나눠서 돌려준다. 반복 기념일 줄이
    아니면 빈 목록.

    두 번째 이후 항목은 앞 항목의 설명과 _ENTRY_SEPARATORS로 갈라져 있을 때만 인정한다.
    설명 본문에도 `05-11`류 숫자가 섞여 있어서(예: "2021-04-12 별세", "49재는 5/28
    청주"), 구분자를 요구하지 않으면 설명 한가운데를 새 항목으로 오인한다. 첫 항목이
    줄머리(`- `)에 바로 오지 않는 줄도 같은 이유로 통째로 버린다 — 단발성 일정
    (`- 2026-11-22: ...`)의 뒷부분이 반복 기념일로 잡히는 걸 막는 것도 이 검사다.
    """
    body = line.lstrip()
    if not body.startswith("-"):
        return []
    body = body[1:]

    heads: List[re.Match] = []
    for match in _RECURRING_HEAD.finditer(body):
        preceding = body[:match.start()] if not heads else body[heads[-1].end():match.start()]
        if not heads:
            if preceding.strip():
                return []
        elif not preceding.rstrip().endswith(tuple(_ENTRY_SEPARATORS)):
            continue
        heads.append(match)

    entries = []
    for i, match in enumerate(heads):
        end = heads[i + 1].start() if i + 1 < len(heads) else len(body)
        desc = body[match.end():end].rstrip().rstrip(_ENTRY_SEPARATORS).rstrip()
        if not desc:
            continue
        month, day, kind = match.group(1), match.group(2), match.group(3)
        entries.append({
            "month": int(month),
            "day": int(day),
            "kind": kind or "양력",
            "source": f"{month}-{day}",
            "desc": desc,
        })
    return entries


def _parse_occasions(today: date) -> List[Dict[str, Any]]:
    """schedule/*.md를 훑어 (양력 날짜, 설명) 목록으로. 해석 못 한 줄은 버린다."""
    schedule_dir = os.path.join(WIKI_DIR, "schedule")
    if not os.path.isdir(schedule_dir):
        return []

    found: List[Dict[str, Any]] = []
    for path in sorted(glob.glob(os.path.join(schedule_dir, "*.md"))):
        if os.path.basename(path) in _EXCLUDED_FILENAMES:
            continue
        content = read_text_file(path, _LOG)
        if not content:
            continue

        for line in content.splitlines():
            recurring = _split_recurring_entries(line)
            if recurring:
                for entry in recurring:
                    when = _next_occurrence(entry["month"], entry["day"], entry["kind"], today)
                    if when:
                        found.append({"date": when, "desc": entry["desc"],
                                      "kind": entry["kind"], "source": entry["source"]})
                continue

            ranged = _RANGE_LINE.match(line)
            if ranged:
                y1, m1, d1, y2, m2, d2, desc = ranged.groups()
                try:
                    start = date(int(y1), int(m1), int(d1))
                    end = date(int(y2 or y1), int(m2), int(d2))
                except ValueError:
                    continue
                if end < start:  # 연말을 넘기는 기간에 끝 연도를 생략한 경우
                    try:
                        end = end.replace(year=end.year + 1)
                    except ValueError:
                        continue
                found.append({"date": start, "end": end, "desc": desc, "kind": None, "source": None})
                continue

            oneoff = _ONEOFF_LINE.match(line)
            if oneoff:
                year, month, day, desc = oneoff.groups()
                try:
                    when = date(int(year), int(month), int(day))
                except ValueError:
                    continue
                found.append({"date": when, "desc": desc, "kind": None, "source": None})

    return found


def _clean_occasion_desc(raw: str) -> str:
    """설명 한 줄을 프롬프트에 넣을 형태로. 강조 기호를 털고 길면 자른다."""
    desc = raw.replace("**", "").strip()
    if len(desc) <= _OCCASION_DESC_CHARS:
        return desc
    # 자를 때 단어 중간에서 끊기지 않게 마지막 공백까지만 남기고, 잘렸음을 표시한다.
    cut = desc[:_OCCASION_DESC_CHARS].rsplit(" ", 1)[0]
    # 자른 자리가 [[위키링크]] 한가운데면 "[[박부"처럼 열린 채로 프롬프트에 남는다.
    # 반쪽짜리 이름은 없는 사람 이름처럼 읽히므로, 닫히지 않은 링크는 통째로 버린다
    # (없는 `]]`를 채워 넣으면 우리가 이름을 지어내는 꼴이라 그건 하지 않는다).
    if cut.count("[[") > cut.count("]]"):
        trimmed = cut[:cut.rfind("[[")].rstrip()
        if trimmed:  # 설명이 링크 하나로 시작하는 경우까지 통째로 날리지는 않는다
            cut = trimmed
    return f"{cut}…"


def _first_wikilink(desc: str) -> str:
    """설명에 처음 등장하는 [[위키링크]] 대상. 없으면 빈 문자열."""
    match = re.search(r"\[\[([^\]|]+)", desc)
    return match.group(1).strip() if match else ""


def _fmt_day(d: date) -> str:
    return f"{d.isoformat()} {_WEEKDAYS[d.weekday()]}"


def _week_phrase(when: date, today: date) -> str:
    """
    "이번 주 O요일"/"다음 주 O요일"을 코드가 정해서 붙인다(주는 월요일 시작).
    LLM에게 D-n만 주면 주 단위 표현을 스스로 만들다 틀린다 — 2026-12-07(월) 체크인이
    D-7인 12/14(월) 기일을 "이번 주 월요일(14일)"이라고 했다. 오늘·내일과 2주 이상
    떨어진 날은 붙이지 않는다(D-n과 날짜로 충분하다).
    """
    days_left = (when - today).days
    if days_left <= 1:
        return ""
    week_gap = (when - timedelta(days=when.weekday()) - (today - timedelta(days=today.weekday()))).days // 7
    name = _WEEKDAYS[when.weekday()]
    if week_gap == 0:
        return f", 이번 주 {name}요일"
    if week_gap == 1:
        return f", 다음 주 {name}요일"
    return ""


def _ongoing_line(start: date, end: date, today: date, desc: str) -> str:
    """기간 일정이 오늘 진행 중일 때의 한 줄. 며칠째인지, 마지막 날이 언제인지 박아준다."""
    total = (end - start).days + 1
    nth = (today - start).days + 1
    if today == end:
        tail = "오늘이 마지막 날"
    elif (end - today).days == 1:
        tail = f"내일({_fmt_day(end)})이 마지막 날"
    else:
        tail = f"마지막 날 {_fmt_day(end)}"
    return f"- 진행 중 ({_fmt_day(start)} ~ {_fmt_day(end)}, {total}일 중 {nth}일째, {tail}): {desc}"


def get_upcoming_occasions(today: Optional[date] = None,
                           horizon_days: int = UPCOMING_HORIZON_DAYS) -> str:
    """
    오늘부터 horizon_days 안에 있는 기념일·일정을 **날짜를 계산해서** 돌려준다.

    get_schedule_context()가 파일 원문을 통째로 넘기는 것과 역할이 다르다. 원문만
    넘기면 "오늘 또는 내일에 해당하는 게 있나"를 LLM이 매번 스스로 날짜 계산해야 하고,
    **음력은 아예 틀린다** — 2026-08-26 사용자가 어머니 생신을 물었을 때 봇은 음력
    7/19를 양력 8/30이라 답했고(정답 8/31), 다시 확인을 요청받고도 8/30이라 답했으며,
    그 틀린 날짜로 8/27 체크인에서 먼저 언급까지 했다. 사용자가 직접 정정해야 했다.
    여기서 D-n과 양력 날짜를 계산해 박아주면 그 계산이 프롬프트에서 사라진다.

    원문(get_schedule_context)은 그대로 같이 넘긴다 — "조율 중, 확정 아님" 같은
    뉘앙스는 파싱으로 못 살리고 LLM이 읽어야 하는 정보다.
    """
    today = today or date.today()
    horizon = today + timedelta(days=horizon_days)

    upcoming = [
        o for o in _parse_occasions(today)
        if today <= o["date"] <= horizon or (o.get("end") and o["date"] <= today <= o["end"])
    ]
    if not upcoming:
        return NO_UPCOMING_OCCASIONS

    lines = []
    seen = set()
    for occasion in sorted(upcoming, key=lambda o: o["date"]):
        when = occasion["date"]
        desc = _clean_occasion_desc(occasion["desc"])

        # 같은 날짜에 같은 사람이 두 번 나오면 위키가 일부러 교차 등재한 것이다
        # (기념일.md의 "11-23 교제 기념일"과 일정.md의 "11-23 12주년"이 그 예 —
        # 후자에 "[[기념일]]에도 등재"라고 적혀 있다). 먼저 읽힌 쪽만 남긴다.
        #
        # 위키링크가 없으면 설명 자체를 키로 쓴다. 링크 없음을 빈 문자열로 두면 같은
        # 날짜의 서로 다른 항목이 전부 한 키로 뭉쳐 뒤엣것이 조용히 사라진다 —
        # 기념일.md의 기일 6건 중 3건(큰이모, 외할머니, 02-28 작은아빠)이 링크가 없어서
        # 실재하는 위험이고, 없어진 쪽은 로그에도 남지 않아 알아챌 방법이 없다.
        key = (when, _first_wikilink(desc) or desc)
        if key in seen:
            continue
        seen.add(key)

        end = occasion.get("end")
        if end and when <= today:
            lines.append(_ongoing_line(when, end, today, desc))
            continue

        days_left = (when - today).days
        label = "오늘" if days_left == 0 else ("내일" if days_left == 1 else f"D-{days_left}")
        lunar_note = (
            f" (음력 {occasion['source']}을 올해 양력으로 환산)"
            if occasion["kind"] == "음력" else ""
        )
        span = f" ~ {_fmt_day(end)}까지" if end else ""
        lines.append(
            f"- {label} ({when.isoformat()} {_WEEKDAYS[when.weekday()]}{_week_phrase(when, today)}{span}): "
            f"{desc}{lunar_note}"
        )

    return "\n".join(lines)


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

    return read_text_file(candidate, _LOG)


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
        content = read_text_file(path, _LOG)
        if content is None:
            continue
        results.append({"title": title, "content": content.strip()[:max_chars_per_page]})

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
        content = read_text_file(path, _LOG)
        if content is None:
            continue
        lines = content.splitlines()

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
