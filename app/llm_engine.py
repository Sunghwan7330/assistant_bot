import asyncio
import json
from datetime import datetime
from typing import Dict, Any, List

from app.config import get_prompt
from app.logger import logger
from app.obsidian_writer import DailyNote
from app.wiki_reader import get_wiki_profile, search_wiki, get_schedule_context
from app.llm_providers import get_provider
from app.bot_tools import TOOL_SPECS, execute_tool

provider = get_provider()

def clean_json_text(raw_text: str) -> str:
    text = raw_text.strip()
    if text.startswith("```json"):
        text = text[7:]
    elif text.startswith("```"):
        text = text[3:]
    if text.endswith("```"):
        text = text[:-3]
    return text.strip()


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


def _retry_delay_for(error: Exception, default_delay: float) -> float:
    """
    재시도 전에 얼마나 기다릴지. 백오프는 "서버가 잠깐 과부하"(503 등)일 때나 의미가
    있고, JSON 파싱 실패는 오히려 호출 자체는 멀쩡히 성공했다는 뜻이라 기다려봐야
    달라지는 게 없다. 다시 뽑으면 샘플링이 달라져 성공할 수 있으니 호출은 한 번 더
    하되, 사용자를 세워두는 대기는 건너뛴다.
    """
    return 0 if isinstance(error, LLMJsonError) else default_delay


def render_template(template_str: str, **kwargs) -> str:
    res = template_str
    for key, value in kwargs.items():
        res = res.replace(f"{{{key}}}", str(value))
    return res

async def process_user_message(
    user_text: str,
    chat_history: List[Dict[str, Any]],
    today_facts: List[str],
    date_str: str
) -> Dict[str, Any]:
    """
    Processes user incoming message using prompt templates, extracts facts and target date.
    async인 이유: generate_daily_note_markdown과 동일 — 동기 SDK 호출을 asyncio.to_thread로
    돌려서 재시도 대기 중에도 이벤트 루프(호출자인 bot.py:handle_message)가 막히지 않게
    한다. 다만 여기는 사용자가 실시간으로 답을 기다리는 경로라 재시도는 1회만, 3초 후로
    짧게 둔다 — 503 한 번에 바로 "오류 발생" 폴백으로 가던 것을 완화하되, 사용자를
    너무 오래 기다리게 하지는 않는다.
    """
    if not provider.available:
        return {
            "response_text": "LLM API 키가 설정되지 않았습니다. .env 파일을 확인해 주세요.",
            "target_date": date_str,
            "extracted_facts": [],
            "reminder_intent": None
        }

    # Load prompt templates
    persona = get_prompt("persona")
    template = get_prompt("process_message")

    wiki_matches = search_wiki(user_text)
    wiki_context = ""
    if wiki_matches:
        wiki_context = "\n[관련 위키 페이지]:\n" + "\n".join(
            f"### {m['title']}\n{m['content']}" for m in wiki_matches
        )

    facts_summary = "\n".join([f"- {f}" for f in today_facts]) if today_facts else "없음"
    recent_history_str = "\n".join([f"{h['sender']}: {h['message_text']}" for h in chat_history[-6:]])

    now = datetime.now()
    weekdays = ["월요일", "화요일", "수요일", "목요일", "금요일", "토요일", "일요일"]
    weekday_str = weekdays[now.weekday()]

    prompt = f"{persona}\n\n" + render_template(
        template,
        wiki_profile=get_wiki_profile(),
        current_time=now.strftime("%Y-%m-%d %H:%M:%S"),
        current_date=date_str,
        weekday=weekday_str,
        facts_summary=facts_summary,
        recent_history=recent_history_str,
        user_text=user_text,
        wiki_context=wiki_context
    )

    retry_delays = [3]  # 초 단위. 총 2회 시도. 사용자가 기다리는 경로라 짧게.
    last_error = None
    for attempt in range(len(retry_delays) + 1):
        try:
            response_text = await asyncio.to_thread(
                provider.generate_with_tools, prompt, tools=TOOL_SPECS, tool_executor=execute_tool
            )
            res_json = parse_llm_json(response_text)
            if "target_date" not in res_json or not res_json["target_date"]:
                res_json["target_date"] = date_str
            return res_json
        except Exception as e:
            last_error = e
            if attempt < len(retry_delays):
                delay = _retry_delay_for(e, retry_delays[attempt])
                logger.warning(f"[LLM Error in process_user_message] (재시도 {attempt + 1}/{len(retry_delays)}, {delay}초 후): {e}")
                if delay:
                    await asyncio.sleep(delay)

    logger.error(f"[LLM Error in process_user_message]: 재시도 모두 실패: {last_error}")
    return {
        "response_text": "죄송합니다, 대화 처리 중 오류가 발생했습니다.",
        "target_date": date_str,
        "extracted_facts": [],
        "reminder_intent": None
    }

async def evaluate_proactive_checkin(
    checkin_topic: str,
    today_facts: List[str],
    chat_history: List[Dict[str, Any]]
) -> Dict[str, Any]:
    """
    Evaluates whether a proactive message should be sent for a scheduled checkpoint.
    async인 이유: process_user_message와 동일하게 asyncio.to_thread + asyncio.sleep으로
    이벤트 루프를 막지 않으면서 재시도한다. 사용자가 실시간으로 기다리는 경로가 아니라
    generate_daily_note_markdown과 같은 여유 있는 백오프(5초/15초, 총 3회)를 쓴다.
    """
    if not provider.available:
        return {"should_send": False, "message_to_send": ""}

    persona = get_prompt("persona")
    template = get_prompt("proactive_checkin")

    facts_summary = "\n".join([f"- {f}" for f in today_facts]) if today_facts else "없음"
    recent_history_str = "\n".join([f"{h['sender']}: {h['message_text']}" for h in chat_history[-6:]])
    current_time_str = datetime.now().strftime("%Y-%m-%d %H:%M:%S")

    prompt = f"{persona}\n\n" + render_template(
        template,
        wiki_profile=get_wiki_profile(),
        current_time=current_time_str,
        checkin_topic=checkin_topic,
        facts_summary=facts_summary,
        recent_history=recent_history_str,
        schedule_context=get_schedule_context()
    )

    retry_delays = [5, 15]  # 초 단위. 총 3회 시도. daily_note와 동일 패턴.
    last_error = None
    for attempt in range(len(retry_delays) + 1):
        try:
            response_text = await asyncio.to_thread(provider.generate_text, prompt, json_mode=True)
            return parse_llm_json(response_text)
        except Exception as e:
            last_error = e
            if attempt < len(retry_delays):
                delay = _retry_delay_for(e, retry_delays[attempt])
                logger.warning(f"[Proactive Checkin LLM Error] (재시도 {attempt + 1}/{len(retry_delays)}, {delay}초 후): {e}")
                if delay:
                    await asyncio.sleep(delay)

    logger.error(f"[Proactive Checkin LLM Error]: 재시도 모두 실패: {last_error}")
    return {"should_send": False, "message_to_send": ""}

def _daily_note_fallback(date_str: str, today_facts: List[str]) -> DailyNote:
    """
    LLM 합성이 불가능할 때의 맨몸 대체본. 일기가 아직 없으면 이거라도 있는 게 낫지만,
    이미 제대로 된 일기가 있는 자리를 덮어쓰면 파괴다 — 그래서 is_fallback=True를
    달아 보내고, 저장 여부는 save_daily_note_if_not_downgrade가 판단한다.
    """
    body = "\n".join([f"- {f}" for f in today_facts])
    return DailyNote(f"# {date_str} 일과 기록\n\n## 수집된 정보\n{body}", is_fallback=True)


async def generate_daily_note_markdown(
    date_str: str,
    today_facts: List[str],
    chat_history: List[Dict[str, Any]]
) -> DailyNote:
    """
    Synthesizes a structured Obsidian Daily Note in Markdown using prompts/daily_note.md.

    본문만이 아니라 DailyNote(markdown, is_fallback)를 돌려준다 — 호출부가 "재시도를
    다 쓰고 맨몸 fact 나열로 떨어졌다"를 구분할 수 있어야 하기 때문이다. 구분이
    없던 시절, 소급 일기 갱신이 폴백으로 멀쩡한 과거 일기를 덮어써서 실제로 하나가
    날아갔다 (obsidian_writer.save_daily_note_if_not_downgrade 참고).
    async인 이유: 재시도 대기(time.sleep)가 봇의 유일한 asyncio 이벤트 루프를 최대
    20초간 통째로 멈춰 세우던 문제 때문 — asyncio.sleep으로 바꾸고, 동기 SDK 호출인
    provider.generate_text() 자체도 asyncio.to_thread로 별도 스레드에 위임해 호출자
    (bot.py/scheduler.py, 둘 다 이미 async 함수)가 await하는 동안 루프가 막히지 않게 한다.
    """
    if not provider.available:
        return _daily_note_fallback(date_str, today_facts)

    template = get_prompt("daily_note")

    facts_summary = "\n".join([f"- {f}" for f in today_facts]) if today_facts else "수집된 정보 없음"
    full_chat_str = "\n".join([f"[{h['timestamp']}] {h['sender']}: {h['message_text']}" for h in chat_history])

    prompt = render_template(
        template,
        date_str=date_str,
        wiki_profile=get_wiki_profile(),
        facts_summary=facts_summary,
        full_chat_str=full_chat_str
    )

    # 자정 job의 산출물(그 날의 실제 일기)이라 폴백(단순 fact 나열)으로 바로 넘어가기
    # 전에 일시적 과부하(503 등)는 몇 번 재시도한다. 실제로 이틀 연속 자정 정각에
    # 503으로 폴백된 사례가 있었음.
    retry_delays = [5, 15]  # 초 단위. 총 3회 시도.
    last_error = None
    for attempt in range(len(retry_delays) + 1):
        try:
            text = (await asyncio.to_thread(provider.generate_text, prompt)).strip()
            if text.startswith("```markdown"):
                text = text[11:]
            elif text.startswith("```"):
                text = text[3:]
            if text.endswith("```"):
                text = text[:-3]
            return DailyNote(text.strip(), is_fallback=False)
        except Exception as e:
            last_error = e
            if attempt < len(retry_delays):
                logger.warning(f"[Daily Note LLM Error] (재시도 {attempt + 1}/{len(retry_delays)}, {retry_delays[attempt]}초 후): {e}")
                await asyncio.sleep(retry_delays[attempt])

    logger.error(f"[Daily Note LLM Error]: 재시도 모두 실패, 폴백 사용. 마지막 에러: {last_error}")
    return _daily_note_fallback(date_str, today_facts)
