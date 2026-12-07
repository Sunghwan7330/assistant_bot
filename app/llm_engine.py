"""
LLM 호출부. 프롬프트를 조립해서 provider에 넘기고, 돌아온 텍스트를 이 봇이 쓰는
형태(dict / DailyNote)로 바꿔주는 세 함수가 전부다:

  - process_user_message        : 사용자 메시지 한 건 처리 (tool-use 포함)
  - evaluate_proactive_checkin  : 먼저 말을 걸지 말지 판단
  - generate_daily_note_markdown: 하루치 일기 합성

어느 프로바이더(Gemini/Claude)가 붙어 있는지는 여기서 몰라도 된다 —
llm_providers.get_provider()가 골라준 객체의 공통 인터페이스만 쓴다.
"""
import asyncio
import json
from datetime import datetime, timedelta
from typing import Any, Awaitable, Callable, Dict, List, Sequence, TypeVar

from app.config import get_prompt
from app.database import get_today_facts
from app.logger import logger
from app.obsidian_writer import DailyNote, read_daily_note, search_daily_notes
from app.wiki_reader import (
    get_wiki_profile,
    search_wiki,
    get_schedule_context,
    get_upcoming_occasions,
)
from app.llm_providers import get_provider
from app.bot_tools import TOOL_SPECS, execute_tool

provider = get_provider()

T = TypeVar("T")

WEEKDAY_NAMES = ["월요일", "화요일", "수요일", "목요일", "금요일", "토요일", "일요일"]

# 능동형 체크인이 "오늘 아직 비어 있는 칸"을 알고 말을 걸 수 있게 하는 목록.
# (표시 이름, 이 시각 이후부터 물을 수 있음, 이미 기록됐는지 판정할 키워드)
# 일부러 짧게 유지한다 — 체크리스트를 다 채우는 게 목적이 아니라, 말을 건다면
# 무엇을 짚을지 하나 고르라고 힌트를 주는 것뿐이다.
CHECKIN_COVERAGE = (
    ("기상·아침", 9, ("기상", "일어", "아침", "출근")),
    ("점심", 13, ("점심",)),
    ("운동", 20, ("운동", "헬스", "등산", "산책", "러닝", "홈트", "치닝", "데드리프트", "자전거", "스트레칭")),
    # "술" 한 글자는 쓰지 않는다 — 기술/예술/수술/미술에 전부 걸린다. 이 사용자는
    # 개발·AI 이야기를 자주 하므로 "기술" 한 번이면 두 군데가 동시에 틀어진다:
    # _missing_coverage가 저녁을 이미 기록된 걸로 오판해 20:30 체크인이 저녁을 안 짚고,
    # _recent_comparable이 `저녁 식사("술"): … 기술 …` 같은 헛다리 비교를 만든다.
    ("저녁 식사", 20, ("저녁", "야식", "회식", "술자리", "음주", "맥주", "소주", "반주")),
    ("오늘의 기분·소감", 20, ("기분", "즐거", "힘들", "피곤", "아쉬", "뿌듯", "스트레스", "행복",
                              "우울", "짜증", "만족", "설레", "불안", "보람", "개운", "지침",
                              "좋았", "재밌", "재미", "홀가분", "후련")),
)
NO_MISSING_TOPICS = "없음 (지금까지 들어온 기록으로 충분합니다)"

# 오늘 이미 기록된 항목의 '직전 기록'을 찾아줄 때 제외할 항목. 기분·소감은 비교해봐야
# "지난번엔 뿌듯하셨는데"가 되어 감정을 유도가 아니라 압박하는 말이 된다.
# 점심·저녁 메뉴는 비교해봐야 사용자에게 남는 게 없다 — 2026-12-05 체크인의 "지난번
# 11/29엔 삶은 계란이었는데 오늘은 그릭요거트"류는 기억력 과시일 뿐 쓸모가 없었다.
# 기상 시각·운동처럼 수치와 흐름이 있는 것만 비교 대상으로 남긴다.
COMPARABLE_EXCLUDED = ("오늘의 기분·소감", "점심", "저녁 식사")
# 한 번에 넘기는 비교 대상 수. 체크인은 어차피 하나만 골라 말하므로 후보만 몇 개 준다.
MAX_COMPARABLE_TOPICS = 3
# 지난 일기를 몇 건까지 훑어보고 '직전 기록'을 고를지. 같은 날 일기에서 최대 3줄이
# 걸리므로 오늘·오늘 근처 기록을 건너뛰고도 과거 것이 남을 만큼은 봐야 한다.
_COMPARABLE_SEARCH_LIMIT = 12
NO_COMPARABLE = "없음 (오늘 기록과 견줄 지난 기록을 찾지 못했습니다)"
# 비교 대상으로 쓸 수 없는 줄의 최소 길이. 일기에는 "## 🍱 점심" 같은 시간대 섹션
# 제목이 항상 있어서, 걸러내지 않으면 '점심'으로 찾을 때마다 내용이 아니라 제목이
# 먼저 걸린다 (실제 볼트로 확인: "점심" -> "## 🍱 점심"만 나왔다).
_MIN_COMPARABLE_LINE_CHARS = 10

YESTERDAY_NOTE_MISSING = "(어제 일기가 아직 없습니다.)"

# 대화 처리 프롬프트에 오늘과 함께 넣어줄 과거 날짜 수. 소급 기록은 "어제/그저께 뭐
# 했었지"가 대부분이라 3일이면 닿는다. 하루 fact는 10~20개 수준이라 비용도 작다.
RETRO_FACT_DAYS = 3

# 재시도 간격(초). 시도 횟수는 len(delays) + 1이다.
# 사용자가 실시간으로 답을 기다리는 경로라 짧게 한 번만 — 503 한 번에 바로 "오류
# 발생" 폴백으로 가던 것은 막되, 너무 오래 세워두지는 않는다.
USER_FACING_RETRY_DELAYS = (3,)
# 아무도 기다리지 않는 백그라운드 경로(스케줄 job)라 여유 있게 두 번 더 시도한다.
BACKGROUND_RETRY_DELAYS = (5, 15)


# --------------------------------------------------------------------------
# LLM 응답 텍스트 다루기
# --------------------------------------------------------------------------

def _strip_code_fence(text: str, language: str) -> str:
    """```json / ```markdown 같은 코드펜스를 벗겨낸다. 프로바이더 양쪽 다 프롬프트로
    "JSON만 내놔"라고 지시할 뿐 강제 모드를 쓰지 않아서, 펜스가 붙어 오는 일이 잦다."""
    text = text.strip()
    if text.startswith(f"```{language}"):
        text = text[3 + len(language):]
    elif text.startswith("```"):
        text = text[3:]
    if text.endswith("```"):
        text = text[:-3]
    return text.strip()


def clean_json_text(raw_text: str) -> str:
    return _strip_code_fence(raw_text, "json")


class LLMJsonError(ValueError):
    """
    LLM 응답을 JSON으로 해석하지 못했을 때 던진다. 503 같은 프로바이더 장애와
    구분하려고 별도 타입으로 둔다 — 재시도 전 대기 여부가 다르다(_retry_delay_for).
    """


def parse_llm_json(raw_text: str) -> Dict[str, Any]:
    """
    LLM이 뱉은 텍스트를 JSON dict로 파싱한다. 코드펜스 제거(clean_json_text)만으로는
    부족해서 실제로 대화 턴이 통째로 유실된 사례가 있어 두 가지를 더 방어한다:

    1. strict=False: 기본 json.loads는 문자열 값 안에 생 개행/제어문자가 들어있으면
       바로 예외를 던진다. LLM은 response_text 안에 줄바꿈을 이스케이프 없이 그냥
       넣는 일이 잦다 (2026-09-04 20:25 실사례: "Invalid control character at:
       line 2 column 94" — 그 메시지의 응답도 추출된 fact도 전부 날아갔다).
       strict=False면 그 제어문자를 문자열 값의 일부로 그대로 받아들인다.
    2. 바깥쪽 중괄호 블록만 잘라서 재시도: 프롬프트가 JSON만 내놓으라고 해도
       "네, 아래와 같습니다:" 같은 설명이 앞뒤에 붙어 오는 경우가 있다. 첫 '{'부터
       마지막 '}'까지만 남기면 살아난다.

    top-level이 dict가 아니면(예: 문자열 하나만 돌려준 경우) 호출부가 키 접근에서
    엉뚱한 TypeError를 맞기 전에 여기서 LLMJsonError로 잡는다.
    """
    text = clean_json_text(raw_text)

    def _loads(candidate: str) -> Dict[str, Any]:
        parsed = json.loads(candidate, strict=False)
        if not isinstance(parsed, dict):
            raise LLMJsonError(f"JSON 최상위가 객체가 아닙니다: {type(parsed).__name__}")
        return parsed

    try:
        return _loads(text)
    except json.JSONDecodeError as e:
        start, end = text.find("{"), text.rfind("}")
        if start != -1 and end > start:
            try:
                return _loads(text[start:end + 1])
            except json.JSONDecodeError:
                pass
        raise LLMJsonError(f"{e} / 원문 앞부분: {text[:200]!r}") from e


# --------------------------------------------------------------------------
# 재시도
# --------------------------------------------------------------------------

def _retry_delay_for(error: Exception, default_delay: float) -> float:
    """
    재시도 전에 얼마나 기다릴지. 백오프는 "서버가 잠깐 과부하"(503 등)일 때나 의미가
    있고, JSON 파싱 실패는 오히려 호출 자체는 멀쩡히 성공했다는 뜻이라 기다려봐야
    달라지는 게 없다. 다시 뽑으면 샘플링이 달라져 성공할 수 있으니 호출은 한 번 더
    하되, 사용자를 세워두는 대기는 건너뛴다.
    """
    return 0 if isinstance(error, LLMJsonError) else default_delay


async def _with_retries(
    label: str,
    retry_delays: Sequence[float],
    call: Callable[[], Awaitable[T]],
) -> T:
    """
    call()을 최대 len(retry_delays)+1회 시도하고, 끝내 실패하면 마지막 예외를 그대로
    올린다 (폴백을 무엇으로 할지는 호출부마다 다르므로 여기서 정하지 않는다).

    세 LLM 함수가 이 루프를 각자 복붙하고 있었다. 대기는 반드시 asyncio.sleep이어야
    한다 — 예전의 time.sleep은 봇의 유일한 이벤트 루프를 최대 20초간 통째로 멈춰
    세워서, 재시도 도중엔 다른 메시지도 스케줄 job도 전부 밀렸다.
    """
    last_error: Exception = RuntimeError(f"{label}: 시도조차 하지 못했습니다")
    for attempt in range(len(retry_delays) + 1):
        try:
            return await call()
        except Exception as e:
            last_error = e
            if attempt < len(retry_delays):
                delay = _retry_delay_for(e, retry_delays[attempt])
                logger.warning(f"[{label}] (재시도 {attempt + 1}/{len(retry_delays)}, {delay}초 후): {e}")
                if delay:
                    await asyncio.sleep(delay)
    raise last_error


# --------------------------------------------------------------------------
# 프롬프트 조립
# --------------------------------------------------------------------------

def render_template(template_str: str, **kwargs) -> str:
    """prompts/*.md의 {placeholder}를 값으로 치환한다. Jinja가 아니라 단순
    문자열 치환이다 — 조건문도 이스케이프도 없다."""
    res = template_str
    for key, value in kwargs.items():
        res = res.replace(f"{{{key}}}", str(value))
    return res


def _format_facts(today_facts: List[str], empty_label: str) -> str:
    return "\n".join(f"- {f}" for f in today_facts) if today_facts else empty_label


def _facts_by_recent_days(today_facts: List[str], date_str: str) -> str:
    """
    오늘 것에 더해 최근 며칠치 fact를 날짜별로 묶어 돌려준다. 대화 처리 프롬프트에만
    쓴다 — 체크인/일기 합성은 언제나 특정 하루만 다루므로 오늘 것이면 충분하다.

    오늘 것만 넣던 시절 소급 기록(target_date가 과거)이 사각지대였다. 모델은 그 과거
    날짜에 이미 무엇이 적혀 있는지 볼 수가 없으니 "이미 있는 사실은 다시 뽑지 마라"는
    규칙이 비교할 대상 자체가 없었다. 2026-09-15 09:16에 사용자가 9/14 점심을 다시
    이야기하자, 전날 이미 저장돼 있던 fact들이 표현만 바뀐 채 그대로 또 저장됐다
    (`…와 함께 담미온에서` -> `점심으로 …와 '담미온'에서`). 저장측 중복 체크는 완전
    일치라 이런 재서술을 걸러내지 못하므로, 애초에 모델이 보고 피하게 하는 쪽이 맞다.

    target_date를 정하는 것도 같은 LLM 호출이라 "그 날짜의 fact만 골라 넣기"는 닭과
    달걀이다. 그래서 최근 며칠을 한꺼번에 넣고 모델이 해당 날짜 칸을 보게 한다.
    """
    sections = [f"[{date_str} (오늘)]\n{_format_facts(today_facts, '- (없음)')}"]

    try:
        today = datetime.strptime(date_str, "%Y-%m-%d")
    except ValueError:
        return sections[0]

    for delta in range(1, RETRO_FACT_DAYS + 1):
        past = (today - timedelta(days=delta)).strftime("%Y-%m-%d")
        past_facts = get_today_facts(past)
        if past_facts:
            sections.append(f"[{past}]\n{_format_facts(past_facts, '- (없음)')}")

    return "\n\n".join(sections)


def _format_recent_history(chat_history: List[Dict[str, Any]], limit: int = 6) -> str:
    """
    타임스탬프를 반드시 남긴다 — 이게 없으면 어젯밤에 답 없이 끝난 메시지가 방금 오간
    대화처럼 보여서, 다음날 체크인이 그걸 살아있는 스레드로 착각해 이어받는 문제가 있었다
    (예: 22:30 회고 질문에 답이 없었는데 다음날 09:00 체크인이 같은 질문을 반복).
    """
    return "\n".join(f"[{h['timestamp']}] {h['sender']}: {h['message_text']}" for h in chat_history[-limit:])


def _format_full_history(chat_history: List[Dict[str, Any]]) -> str:
    return "\n".join(f"[{h['timestamp']}] {h['sender']}: {h['message_text']}" for h in chat_history)


def _weekday_of(date_str: str) -> str:
    """YYYY-MM-DD의 요일. 일기는 '오늘'이 아니라 지정된 날짜를 쓰므로 now()가 아니라 이걸 쓴다."""
    try:
        return WEEKDAY_NAMES[datetime.strptime(date_str, "%Y-%m-%d").weekday()]
    except ValueError:
        return ""


def _missing_coverage(today_facts: List[str], now: datetime) -> str:
    """
    오늘 기록에서 아직 비어 있는 항목을 이름으로 나열한다. 체크인이 "뭐라도 말 걸기"가 아니라
    "비어 있는 칸 하나를 짚기"를 할 수 있게 하는 힌트다.

    시각 게이트가 있는 이유: 아침 9시에 "저녁 식사 기록이 없다"고 알려봐야 당연한 소리이고,
    그걸 근거로 말을 걸면 금지된 '미래 일정 사전 질문'이 되어버린다.
    """
    joined = " ".join(today_facts)
    missing = [
        name for name, after_hour, keywords in CHECKIN_COVERAGE
        if now.hour >= after_hour and not any(k in joined for k in keywords)
    ]
    return ", ".join(missing) if missing else NO_MISSING_TOPICS


def _is_comparable_line(line: str) -> bool:
    """
    일기에서 뽑아온 줄이 '지난 기록'으로 쓸 만한지. 제목 줄(`## 🍱 점심`)과 frontmatter
    구분선은 키워드를 포함해도 내용이 없어서, 그대로 넘기면 체크인이 "지난번엔 점심이
    점심이셨네요" 꼴이 된다.
    """
    stripped = line.strip()
    if stripped.startswith("#") or stripped.startswith("---"):
        return False
    return len(stripped.lstrip("-*> ").strip()) >= _MIN_COMPARABLE_LINE_CHARS


def _is_weekday_str(date_str: str) -> bool:
    """YYYY-MM-DD가 평일(월~금)인지. 실패하면(형식이 깨졌으면) 평일로 취급해
    필터를 무력화하지 않는다 — 비교 후보를 아예 못 찾는 쪽이 잘못 비교하는 쪽보다 낫다."""
    try:
        return datetime.strptime(date_str, "%Y-%m-%d").weekday() < 5
    except ValueError:
        return True


def _recent_comparable(today_facts: List[str], date_str: str) -> str:
    """
    오늘 기록에 **이미 들어온** 활동의 '직전 기록'을 지난 일기에서 찾아 한 줄씩 돌려준다.

    _missing_coverage가 비어 있는 칸을 짚게 하는 힌트라면, 이건 그 반대다 — 이미 채워진
    칸을 지난 기록과 견주게 한다. 빈 칸을 알려주면 돌아오는 건 또 하나의 사실뿐이지만
    (측정: 2026-08-13~09-13 사용자 발화 175건 중 감정·소감이 담긴 건 1건), "지난번보다
    한 세트 줄었다" 같은 차이는 사실로 답할 수가 없어서 자연히 "어땠는지"가 따라온다.

    검색 키워드로 CHECKIN_COVERAGE의 키워드 중 **오늘 실제로 걸린 것**을 쓰는 게 핵심이다.
    오늘 fact에 "데드리프트"가 있으면 '운동'이 아니라 "데드리프트"로 찾으므로, 종목이
    같은 기록만 비교 대상이 된다.

    평일/주말이 다른 기록끼리는 비교하지 않는다 — 2026-09-14(월) 12:30 점심 체크인이
    "7:40 기상"을 오늘보다 하루 전 평일이 아니라 09-13(일, 08:00 기상)과 비교해 "20분
    일찍"이라고 말했는데, 실제로는 평소와 같은 평일 기상 시각이라 사용자가 직접 정정해야
    했다. 이 사용자는 평일 기상 패턴(위키 프로필: 07:30~07:40)이 주말과 다르므로, 같은
    성격의 날끼리만 견줘야 "며칠 전보다 일렀다/늦었다"는 말이 의미가 있다.

    시각 게이트는 없다 — 이미 기록된 것만 다루므로 "아직 안 한 일을 미리 묻는" 위험이
    애초에 없다.
    """
    joined = " ".join(today_facts)
    lines: List[str] = []
    today_is_weekday = _is_weekday_str(date_str)

    for name, _after_hour, keywords in CHECKIN_COVERAGE:
        if name in COMPARABLE_EXCLUDED:
            continue
        matched = next((k for k in keywords if k in joined), None)
        if not matched:
            continue

        for hit in search_daily_notes(matched, max_results=_COMPARABLE_SEARCH_LIMIT):
            # 오늘(그리고 소급 갱신 중이면 그 이후) 일기는 비교 대상이 아니다.
            if hit["date"] >= date_str or not _is_comparable_line(hit["line"]):
                continue
            if _is_weekday_str(hit["date"]) != today_is_weekday:
                continue
            lines.append(f"- {name}(\"{matched}\"): {hit['date']} 일기 — {hit['line']}")
            break

        if len(lines) >= MAX_COMPARABLE_TOPICS:
            break

    return "\n".join(lines) if lines else NO_COMPARABLE


def _yesterday_note(date_str: str) -> str:
    """
    date_str 하루 전 일기 본문. 대화 중에 "평소와 달라진 점"을 짚으려면 비교할 어제가
    있어야 하는데, 지금까지 프롬프트에 들어가던 위키 프로필(나.md)은 몇 달을 뭉친
    종합 초상이라 "어제보다 늦게 일어났다" 같은 건 알 수가 없었다. 위키는 새벽 compile
    기준이라 어제 일이 아직 안 들어가 있는 경우도 많다.

    파일이 없거나(아직 자정 합성 전) 날짜 형식이 깨졌으면 안내 문구로 대체한다 —
    여기서 예외가 나면 메시지 처리 전체가 죽는다.
    """
    try:
        prev = (datetime.strptime(date_str, "%Y-%m-%d") - timedelta(days=1)).strftime("%Y-%m-%d")
    except ValueError:
        return YESTERDAY_NOTE_MISSING

    content = read_daily_note(prev)
    return f"[{prev} 일기]\n{content.strip()}" if content and content.strip() else YESTERDAY_NOTE_MISSING


def _format_wiki_context(user_text: str) -> str:
    """사용자 메시지에 이름이 등장하는 위키 페이지들을 프롬프트에 끼워 넣을 형태로."""
    wiki_matches = search_wiki(user_text)
    if not wiki_matches:
        return ""
    return "\n[관련 위키 페이지]:\n" + "\n".join(
        f"### {m['title']}\n{m['content']}" for m in wiki_matches
    )


# --------------------------------------------------------------------------
# 1. 사용자 메시지 처리
# --------------------------------------------------------------------------

def _process_message_fallback(date_str: str, response_text: str) -> Dict[str, Any]:
    """LLM을 못 쓰는 상황에서도 호출부(bot.process_text_message)가 기대하는 키는
    전부 채워서 돌려준다 — 키가 빠지면 응답 전송 자체가 KeyError로 죽는다."""
    return {
        "response_text": response_text,
        "target_date": date_str,
        "extracted_facts": [],
        "reminder_intent": None,
    }


# 대화 응답의 도구 왕복 상한. 원래 3이었는데 그건 "일기 한 편·위키 한 장"을 읽던 시절
# 기준이고, grep_records로 찾고 read_record로 읽는 탐색은 그것만으로 두 번이 든다.
PROCESS_MESSAGE_MAX_ROUNDS = 6


# 이보다 짧은 메시지("ㅇㅇ", "고마워", "내가 말한거 알아들었어?")는 기록을 찾아볼 거리가 없다.
LOOKUP_MIN_CHARS = 15


def needs_lookup(user_text: str) -> bool:
    """
    provider에게 첫 턴에 도구를 반드시 쓰라고 할지. 프롬프트로만 시키면 약한 모델은 실행마다
    따르다 말다 해서(Flash-Lite 재생에서 15건 중 11건 → 3건), 짧은 맞장구가 아니면 코드로 강제한다.
    정정·소급 요청도 강제 대상이지만, 검색 한 번이 늘 뿐 답은 프롬프트가 1~2문장으로 묶어 둔다.
    """
    return len((user_text or "").strip()) >= LOOKUP_MIN_CHARS


def build_process_message_prompt(
    user_text: str,
    chat_history: List[Dict[str, Any]],
    today_facts: List[str],
    date_str: str,
    now: datetime,
) -> str:
    """
    process_user_message가 provider에 보내는 프롬프트를 만든다.

    따로 떼어 둔 이유는 scripts/replay_eval.py다. 과거 메시지를 그 시각 기준으로
    재생할 때 이 함수를 그대로 불러서, 운영과 똑같은 프롬프트에 now만 바꿔 넣는다.
    """
    return f"{get_prompt('persona')}\n\n" + render_template(
        get_prompt("process_message"),
        wiki_profile=get_wiki_profile(),
        current_time=now.strftime("%Y-%m-%d %H:%M:%S"),
        current_date=date_str,
        weekday=WEEKDAY_NAMES[now.weekday()],
        facts_summary=_facts_by_recent_days(today_facts, date_str),
        recent_history=_format_recent_history(chat_history),
        user_text=user_text,
        yesterday_note=_yesterday_note(date_str),
        upcoming_occasions=get_upcoming_occasions(now.date()),
        wiki_context=_format_wiki_context(user_text),
    )


async def process_user_message(
    user_text: str,
    chat_history: List[Dict[str, Any]],
    today_facts: List[str],
    date_str: str
) -> Dict[str, Any]:
    """
    사용자 메시지 한 건을 처리해서 응답/대상 날짜/추출된 fact/알림 의도를 받아온다.

    async인 이유: 동기 SDK 호출을 asyncio.to_thread로 돌려서 호출·재시도 대기 중에도
    이벤트 루프(호출자인 bot.py:handle_message)가 막히지 않게 한다.
    """
    if not provider.available:
        return _process_message_fallback(
            date_str, "LLM API 키가 설정되지 않았습니다. .env 파일을 확인해 주세요."
        )

    prompt = build_process_message_prompt(user_text, chat_history, today_facts, date_str, datetime.now())

    async def attempt() -> Dict[str, Any]:
        response_text = await asyncio.to_thread(
            provider.generate_with_tools, prompt, tools=TOOL_SPECS, tool_executor=execute_tool,
            max_rounds=PROCESS_MESSAGE_MAX_ROUNDS, require_tool=needs_lookup(user_text),
        )
        return parse_llm_json(response_text)

    try:
        result = await _with_retries("LLM Error in process_user_message", USER_FACING_RETRY_DELAYS, attempt)
    except Exception as e:
        logger.error(f"[LLM Error in process_user_message]: 재시도 모두 실패: {e}")
        return _process_message_fallback(date_str, "죄송합니다, 대화 처리 중 오류가 발생했습니다.")

    if not result.get("target_date"):
        result["target_date"] = date_str
    return result


# --------------------------------------------------------------------------
# 2. 능동형 체크인 판단
# --------------------------------------------------------------------------

async def evaluate_proactive_checkin(
    checkin_topic: str,
    today_facts: List[str],
    chat_history: List[Dict[str, Any]]
) -> Dict[str, Any]:
    """
    정해진 시각에 먼저 말을 걸지(should_send), 건다면 뭐라고 할지(message_to_send)를
    LLM이 판단한다.

    실패했을 때 돌아가는 dict에는 `failed: True`가 붙는다 — 호출부(scheduler)가 "LLM이
    보내지 말라고 판단함"과 "판단 자체를 못 함"을 구분해야 하기 때문이다. 둘 다 조용히
    넘어가던 시절, 2026-09-13 22:30 회고 체크인이 DNS 오류로 3연속 실패해 그날의 유일한
    감정 유도 슬롯이 통째로 사라졌는데 로그 말고는 아무 흔적도 남지 않았다.
    API 키가 없는 경우는 재시도해도 달라질 게 없으니 failed를 달지 않는다.
    """
    if not provider.available:
        return {"should_send": False, "message_to_send": ""}

    now = datetime.now()
    prompt = f"{get_prompt('persona')}\n\n" + render_template(
        get_prompt("proactive_checkin"),
        wiki_profile=get_wiki_profile(),
        current_time=now.strftime("%Y-%m-%d %H:%M:%S"),
        weekday=WEEKDAY_NAMES[now.weekday()],
        checkin_topic=checkin_topic,
        facts_summary=_format_facts(today_facts, "없음"),
        recent_history=_format_recent_history(chat_history),
        schedule_context=get_schedule_context(),
        upcoming_occasions=get_upcoming_occasions(now.date()),
        missing_topics=_missing_coverage(today_facts, now),
        last_comparable=_recent_comparable(today_facts, now.strftime("%Y-%m-%d")),
    )

    async def attempt() -> Dict[str, Any]:
        response_text = await asyncio.to_thread(provider.generate_text, prompt, json_mode=True)
        return parse_llm_json(response_text)

    try:
        return await _with_retries("Proactive Checkin LLM Error", BACKGROUND_RETRY_DELAYS, attempt)
    except Exception as e:
        logger.error(f"[Proactive Checkin LLM Error]: 재시도 모두 실패: {e}")
        return {"should_send": False, "message_to_send": "", "failed": True}


# --------------------------------------------------------------------------
# 3. 일기 합성
# --------------------------------------------------------------------------

def _daily_note_fallback(date_str: str, today_facts: List[str]) -> DailyNote:
    """
    LLM 합성이 불가능할 때의 맨몸 대체본. 일기가 아직 없으면 이거라도 있는 게 낫지만,
    이미 제대로 된 일기가 있는 자리를 덮어쓰면 파괴다 — 그래서 is_fallback=True를
    달아 보내고, 저장 여부는 save_daily_note_if_not_downgrade가 판단한다.
    """
    body = "\n".join(f"- {f}" for f in today_facts)
    return DailyNote(f"# {date_str} 일과 기록\n\n## 수집된 정보\n{body}", is_fallback=True)


async def generate_daily_note_markdown(
    date_str: str,
    today_facts: List[str],
    chat_history: List[Dict[str, Any]]
) -> DailyNote:
    """
    prompts/daily_note.md에 따라 하루치 옵시디언 일기를 합성한다.

    본문만이 아니라 DailyNote(markdown, is_fallback)를 돌려준다 — 호출부가 "재시도를
    다 쓰고 맨몸 fact 나열로 떨어졌다"를 구분할 수 있어야 하기 때문이다. 구분이
    없던 시절, 소급 일기 갱신이 폴백으로 멀쩡한 과거 일기를 덮어써서 실제로 하나가
    날아갔다 (obsidian_writer.save_daily_note_if_not_downgrade 참고).
    """
    if not provider.available:
        return _daily_note_fallback(date_str, today_facts)

    prompt = render_template(
        get_prompt("daily_note"),
        date_str=date_str,
        weekday=_weekday_of(date_str),
        wiki_profile=get_wiki_profile(),
        facts_summary=_format_facts(today_facts, "수집된 정보 없음"),
        full_chat_str=_format_full_history(chat_history),
    )

    async def attempt() -> DailyNote:
        text = await asyncio.to_thread(provider.generate_text, prompt)
        return DailyNote(_strip_code_fence(text, "markdown"), is_fallback=False)

    # 자정 job의 산출물(그 날의 실제 일기)이라 폴백(단순 fact 나열)으로 바로 넘어가기
    # 전에 일시적 과부하(503 등)는 몇 번 재시도한다. 실제로 이틀 연속 자정 정각에
    # 503으로 폴백된 사례가 있었음.
    try:
        return await _with_retries("Daily Note LLM Error", BACKGROUND_RETRY_DELAYS, attempt)
    except Exception as e:
        logger.error(f"[Daily Note LLM Error]: 재시도 모두 실패, 폴백 사용. 마지막 에러: {e}")
        return _daily_note_fallback(date_str, today_facts)
