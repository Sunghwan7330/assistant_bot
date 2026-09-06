"""
LLM 프로바이더 추상화. llm_engine.py는 이 모듈이 골라주는 provider의
generate_text()/generate_with_tools()만 호출하고, Gemini/Claude 각각의 SDK
세부사항은 몰라도 된다.

새 프로바이더를 추가하려면: .available, .generate_text(prompt, json_mode),
.generate_with_tools(prompt, tools, tool_executor, max_rounds)를 구현하는
클래스를 추가하고 get_provider()의 분기에 등록하면 된다. tools는
bot_tools.TOOL_SPECS 형식(JSON Schema 기반 dict 리스트) — 각 provider가
자기 SDK 형식으로 알아서 변환한다.
"""
from typing import Any, Callable, Dict, List

from google import genai
from google.genai import types as genai_types
import anthropic

from app.config import (
    GEMINI_API_KEY,
    GEMINI_MODEL,
    ANTHROPIC_API_KEY,
    CLAUDE_MODEL,
    LLM_PROVIDER,
)
from app.logger import logger

ToolExecutor = Callable[[str, Dict[str, Any]], str]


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

    def generate_with_tools(
        self,
        prompt: str,
        tools: List[Dict[str, Any]],
        tool_executor: ToolExecutor,
        max_rounds: int = 3
    ) -> str:
        genai_tool = genai_types.Tool(function_declarations=[
            genai_types.FunctionDeclaration(
                name=t["name"],
                description=t["description"],
                parameters_json_schema=t["parameters"]
            ) for t in tools
        ])
        # 강제 JSON 모드(response_mime_type)는 tools와 같이 못 쓴다 — 최종 답은
        # 프롬프트 지시 + llm_engine.clean_json_text()의 코드펜스 제거에 맡긴다.
        config = genai_types.GenerateContentConfig(
            tools=[genai_tool],
            automatic_function_calling=genai_types.AutomaticFunctionCallingConfig(disable=True),
        )

        contents = [genai_types.Content(role="user", parts=[genai_types.Part.from_text(text=prompt)])]

        response = None
        for _ in range(max_rounds):
            response = self._client.models.generate_content(
                model=GEMINI_MODEL,
                contents=contents,
                config=config
            )
            function_calls = response.function_calls or []
            if not function_calls:
                return response.text

            contents.append(response.candidates[0].content)
            response_parts = []
            for fc in function_calls:
                result = tool_executor(fc.name, dict(fc.args))
                response_parts.append(genai_types.Part.from_function_response(name=fc.name, response={"result": result}))
            # 문서 예시엔 role="tool"로 나오지만 실제 API는 이걸 거부한다
            # (400 INVALID_ARGUMENT) — 허용되는 건 user/model뿐이라 user로 보낸다.
            contents.append(genai_types.Content(role="user", parts=response_parts))

        logger.warning(f"[GeminiProvider] tool-use 루프가 max_rounds({max_rounds})를 다 쓰고도 안 끝남")
        return response.text if response is not None else ""


def _claude_text(response) -> str:
    """Claude 응답에서 텍스트 블록만 이어붙인다 (tool_use 블록 등은 건너뛴다)."""
    return "".join(block.text for block in response.content if block.type == "text")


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
        return _claude_text(response)

    def generate_with_tools(
        self,
        prompt: str,
        tools: List[Dict[str, Any]],
        tool_executor: ToolExecutor,
        max_rounds: int = 3
    ) -> str:
        claude_tools = [
            {"name": t["name"], "description": t["description"], "input_schema": t["parameters"]}
            for t in tools
        ]
        messages = [{"role": "user", "content": prompt}]

        response = None
        for _ in range(max_rounds):
            response = self._client.messages.create(
                model=CLAUDE_MODEL,
                max_tokens=16000,
                tools=claude_tools,
                messages=messages
            )
            if response.stop_reason != "tool_use":
                return _claude_text(response)

            messages.append({"role": "assistant", "content": response.content})
            tool_results = []
            for block in response.content:
                if block.type == "tool_use":
                    result = tool_executor(block.name, block.input)
                    tool_results.append({
                        "type": "tool_result",
                        "tool_use_id": block.id,
                        "content": result
                    })
            messages.append({"role": "user", "content": tool_results})

        logger.warning(f"[ClaudeProvider] tool-use 루프가 max_rounds({max_rounds})를 다 쓰고도 안 끝남")
        return _claude_text(response) if response is not None else ""


def get_provider():
    """LLM_PROVIDER 설정값으로 프로바이더를 고른다. 아는 값이 아니면 기본값(Gemini)."""
    if LLM_PROVIDER == "claude":
        return ClaudeProvider()
    return GeminiProvider()
