import json
import time
from datetime import datetime
from typing import Dict, Any, List
from google import genai
from google.genai import types

from config import GEMINI_API_KEY, GEMINI_MODEL, get_prompt
from logger import logger
from wiki_reader import get_wiki_profile, search_wiki

client = genai.Client(api_key=GEMINI_API_KEY) if GEMINI_API_KEY else None

def clean_json_text(raw_text: str) -> str:
    text = raw_text.strip()
    if text.startswith("```json"):
        text = text[7:]
    elif text.startswith("```"):
        text = text[3:]
    if text.endswith("```"):
        text = text[:-3]
    return text.strip()

def render_template(template_str: str, **kwargs) -> str:
    res = template_str
    for key, value in kwargs.items():
        res = res.replace(f"{{{key}}}", str(value))
    return res

def process_user_message(
    user_text: str,
    chat_history: List[Dict[str, Any]],
    today_facts: List[str],
    date_str: str
) -> Dict[str, Any]:
    """
    Processes user incoming message using prompt templates, extracts facts and target date.
    """
    if not client:
        return {
            "response_text": "GEMINI_API_KEY가 설정되지 않았습니다. .env 파일을 확인해 주세요.",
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

    try:
        response = client.models.generate_content(
            model=GEMINI_MODEL,
            contents=prompt,
            config=types.GenerateContentConfig(
                response_mime_type="application/json",
                temperature=0.7
            )
        )
        res_json = json.loads(clean_json_text(response.text))
        if "target_date" not in res_json or not res_json["target_date"]:
            res_json["target_date"] = date_str
        return res_json
    except Exception as e:
        logger.error(f"[LLM Error in process_user_message]: {e}")
        return {
            "response_text": "죄송합니다, 대화 처리 중 오류가 발생했습니다.",
            "target_date": date_str,
            "extracted_facts": [],
            "reminder_intent": None
        }

def evaluate_proactive_checkin(
    checkin_topic: str,
    today_facts: List[str],
    chat_history: List[Dict[str, Any]]
) -> Dict[str, Any]:
    """
    Evaluates whether a proactive message should be sent for a scheduled checkpoint.
    """
    if not client:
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
        recent_history=recent_history_str
    )

    try:
        response = client.models.generate_content(
            model=GEMINI_MODEL,
            contents=prompt,
            config=types.GenerateContentConfig(
                response_mime_type="application/json",
                temperature=0.7
            )
        )
        return json.loads(clean_json_text(response.text))
    except Exception as e:
        logger.error(f"[Proactive Checkin LLM Error]: {e}")
        return {"should_send": False, "message_to_send": ""}

def generate_daily_note_markdown(
    date_str: str,
    today_facts: List[str],
    chat_history: List[Dict[str, Any]]
) -> str:
    """
    Synthesizes a structured Obsidian Daily Note in Markdown using prompts/daily_note.md.
    """
    if not client:
        return f"# {date_str} 일과 기록\n\n## 수집된 정보\n" + "\n".join([f"- {f}" for f in today_facts])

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
            response = client.models.generate_content(
                model=GEMINI_MODEL,
                contents=prompt
            )
            text = response.text.strip()
            if text.startswith("```markdown"):
                text = text[11:]
            elif text.startswith("```"):
                text = text[3:]
            if text.endswith("```"):
                text = text[:-3]
            return text.strip()
        except Exception as e:
            last_error = e
            if attempt < len(retry_delays):
                logger.warning(f"[Daily Note LLM Error] (재시도 {attempt + 1}/{len(retry_delays)}, {retry_delays[attempt]}초 후): {e}")
                time.sleep(retry_delays[attempt])

    logger.error(f"[Daily Note LLM Error]: 재시도 모두 실패, 폴백 사용. 마지막 에러: {last_error}")
    return f"# {date_str} 일과 기록\n\n## 수집된 정보\n" + "\n".join([f"- {f}" for f in today_facts])
