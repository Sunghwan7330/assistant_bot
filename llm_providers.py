"""
LLM 프로바이더 추상화. llm_engine.py는 이 모듈이 골라주는 provider의
generate_text()만 호출하고, Gemini/Claude 각각의 SDK 세부사항은 몰라도 된다.

새 프로바이더를 추가하려면: .available과 .generate_text(prompt, json_mode)를
구현하는 클래스를 추가하고 get_provider()의 분기에 등록하면 된다.
"""
from google import genai
from google.genai import types as genai_types
import anthropic

from config import (
    GEMINI_API_KEY,
    GEMINI_MODEL,
    ANTHROPIC_API_KEY,
    CLAUDE_MODEL,
    LLM_PROVIDER,
)


class GeminiProvider:
    def __init__(self):
        self._client = genai.Client(api_key=GEMINI_API_KEY) if GEMINI_API_KEY else None

    @property
    def available(self) -> bool:
        return self._client is not None

    def generate_text(self, prompt: str, json_mode: bool = False) -> str:
        config = genai_types.GenerateContentConfig(response_mime_type="application/json", temperature=0.7) if json_mode else None
        response = self._client.models.generate_content(
            model=GEMINI_MODEL,
            contents=prompt,
            config=config
        )
        return response.text


class ClaudeProvider:
    """
    Gemini의 response_mime_type="application/json" 같은 강제 JSON 모드는 안 쓴다.
    프롬프트 자체가 이미 "JSON으로 답하라"고 지시하고 있고, Claude는 이 지시를
    안정적으로 따르므로 llm_engine.clean_json_text()의 코드펜스 제거로 충분하다.
    """
    def __init__(self):
        self._client = anthropic.Anthropic(api_key=ANTHROPIC_API_KEY) if ANTHROPIC_API_KEY else None

    @property
    def available(self) -> bool:
        return self._client is not None

    def generate_text(self, prompt: str, json_mode: bool = False) -> str:
        response = self._client.messages.create(
            model=CLAUDE_MODEL,
            max_tokens=4096 if json_mode else 16000,
            output_config={"effort": "low" if json_mode else "medium"},
            messages=[{"role": "user", "content": prompt}]
        )
        return "".join(block.text for block in response.content if block.type == "text")


def get_provider():
    if LLM_PROVIDER == "claude":
        return ClaudeProvider()
    return GeminiProvider()
