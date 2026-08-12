import json
from datetime import datetime
from typing import Dict, Any, List
from google import genai
from google.genai import types
from config import GEMINI_API_KEY, GEMINI_MODEL
from obsidian_writer import search_rag_memories

client = genai.Client(api_key=GEMINI_API_KEY) if GEMINI_API_KEY else None

SYSTEM_PERSONA = """
당신은 사용자의 일상을 친근하게 관찰하고 기록하며 조력하는 스마트 AI 개인 비서입니다.
- 말투: 예의 바르면서도 따뜻하고 자연스러운 한국어 구사.
- 주요 임무:
  1. 사용자와 자연스럽게 대화하면서 일상 정보(출근/연차, 식사 메뉴, 퇴근, 약속, 기분 등)를 획득.
  2. 사용자의 최신 답변에서 새로 밝혀진 단순 입증 사실(Fact)을 정확히 추출.
  3. 맥락상 추가 정보가 필요하면 자연스럽게 꼬리 질문을 던짐.
"""

def clean_json_text(raw_text: str) -> str:
    text = raw_text.strip()
    if text.startswith("```json"):
        text = text[7:]
    elif text.startswith("```"):
        text = text[3:]
    if text.endswith("```"):
        text = text[:-3]
    return text.strip()

def process_user_message(
    user_text: str,
    chat_history: List[Dict[str, Any]],
    today_facts: List[str],
    date_str: str
) -> Dict[str, Any]:
    """
    Processes user incoming message, generates bot response, extracts new facts, and checks for reminders/RAG.
    """
    if not client:
        return {
            "response_text": "GEMINI_API_KEY가 설정되지 않았습니다. .env 파일을 확인해 주세요.",
            "extracted_facts": [],
            "rag_used": False
        }
        
    # Check if user is asking about past memories (RAG search trigger)
    rag_context = ""
    rag_used = False
    if any(keyword in user_text for keyword in ["언제", "지난", "저번", "기억", "식당", "누구", "했었지"]):
        memories = search_rag_memories(user_text, n_results=2)
        if memories:
            rag_used = True
            rag_context = "\n[과거 옵시디언 메모리 검색 결과]:\n" + "\n".join([f"- {m['date']}: {m['content'][:300]}" for m in memories])

    facts_summary = "\n".join([f"- {f}" for f in today_facts]) if today_facts else "없음"
    recent_history_str = "\n".join([f"{h['sender']}: {h['message_text']}" for h in chat_history[-6:]])

    prompt = f"""
{SYSTEM_PERSONA}

[현재 날짜 및 시각]: {datetime.now().strftime("%Y-%m-%d %H:%M:%S")}
[오늘 수집된 사실(today_facts)]:
{facts_summary}

[최근 대화 기록]:
{recent_history_str}

[사용자의 최신 메시지]:
"{user_text}"
{rag_context}

다음 JSON 구조로 응답해주세요:
{{
    "response_text": "사용자에게 전할 친절한 답변 (꼬리 질문이 필요한 경우 포함)",
    "extracted_facts": ["새롭게 밝혀진 주요 사실 (없으면 빈 리스트)"],
    "reminder_intent": null // 만약 알림 등록 요청이면 {{"target_time": "YYYY-MM-DD HH:MM:SS", "content": "내용"}}
}}
"""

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
        res_json["rag_used"] = rag_used
        return res_json
    except Exception as e:
        print(f"[LLM Error]: {e}")
        return {
            "response_text": "죄송합니다, 대화 처리 중 오류가 발생했습니다.",
            "extracted_facts": [],
            "rag_used": False
        }

def evaluate_proactive_checkin(
    checkin_topic: str,
    today_facts: List[str],
    chat_history: List[Dict[str, Any]]
) -> Dict[str, Any]:
    """
    Evaluates whether a proactive message should be sent for a scheduled checkpoint,
    accounting for current facts (e.g., user is on leave, user already ate, etc.).
    """
    if not client:
        return {"should_send": False, "message_to_send": ""}

    facts_summary = "\n".join([f"- {f}" for f in today_facts]) if today_facts else "없음"
    recent_history_str = "\n".join([f"{h['sender']}: {h['message_text']}" for h in chat_history[-6:]])
    current_time_str = datetime.now().strftime("%Y-%m-%d %H:%M:%S")

    prompt = f"""
{SYSTEM_PERSONA}

스케줄러에 의한 정기 체크포인트 시간이 되었습니다.

[현재 시각]: {current_time_str}
[체크포인트 주제]: {checkin_topic}
[오늘 수집된 사실 목록(today_facts)]:
{facts_summary}

[최근 대화 기록]:
{recent_history_str}

역할:
오늘 수집된 사실(today_facts)과 대화 맥락을 자율 판단하여, 지금 사용자에게 연락하는 것이 적절한지 판단하세요.
- 예를 들어, 사용자가 아침에 '연차'라고 알려줬는데 18:30에 '퇴근했냐'고 묻는 것은 부적절합니다. (대신 '휴가 잘 보내셨나요?'로 변환)
- 이미 해당 정보가 이미 수집되었고 추가로 물어볼 필요가 없다면 should_send를 false로 하세요.

다음 JSON 형식으로 답하세요:
{{
    "should_send": true 또는 false,
    "message_to_send": "사용자에게 먼저 보낼 능동 메시지 텍스트"
}}
"""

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
        print(f"[Proactive Checkin LLM Error]: {e}")
        return {"should_send": False, "message_to_send": ""}

def generate_daily_note_markdown(
    date_str: str,
    today_facts: List[str],
    chat_history: List[Dict[str, Any]]
) -> str:
    """
    Synthesizes a structured Obsidian Daily Note in Markdown at midnight.
    """
    if not client:
        # Fallback if no LLM key
        return f"# {date_str} 일과 기록\n\n## 수집된 정보\n" + "\n".join([f"- {f}" for f in today_facts])

    facts_summary = "\n".join([f"- {f}" for f in today_facts]) if today_facts else "수집된 정보 없음"
    full_chat_str = "\n".join([f"[{h['timestamp']}] {h['sender']}: {h['message_text']}" for h in chat_history])

    prompt = f"""
당신은 옵시디언 일기 작성 전문 작성자입니다.
오늘({date_str}) 하루 동안 사용자와 비서 봇 간에 이뤄진 대화 및 수집된 사실(today_facts)을 종합하여
옵시디언(Obsidian) Vault에 바로 저장할 수 있는 아름답고 잘 구조화된 마크다운 일기(Daily Note)를 생성하세요.

[수집된 요약 사실(today_facts)]:
{facts_summary}

[하루 대화 로그 전체]:
{full_chat_str}

[작성 지침]:
1. 맨 위에 YAML Frontmatter (date, tags, work_status 등) 포함.
2. <h1>으로 날짜 제목 표시.
3. 시간대별/항목별 세션 (🌅 오전 & 출근, 🍱 점심 식사, 🌆 저녁 & 야간 일정, 📝 하루 요약 및 메모 등).
4. 읽기 쉽고 옵시디언 마크다운 문법에 충실하게 작성 (인용문, 불릿 등).
5. 마크다운 원문 코드만 출력하세요. (```markdown 감싸지 말 것)
"""

    try:
        response = client.models.generate_content(
            model=GEMINI_MODEL,
            contents=prompt
        )
        text = response.text.strip()
        if text.startswith("```markdown"):
            text = text[11:]
        if text.endswith("```"):
            text = text[:-3]
        return text.strip()
    except Exception as e:
        print(f"[Daily Note LLM Error]: {e}")
        return f"# {date_str} 일과 기록\n\n## 수집된 정보\n" + "\n".join([f"- {f}" for f in today_facts])
