"""
Gemini/Claude 양쪽 provider가 공유하는 tool 정의 + 실행 디스패처.

한 번만 정의해두고 llm_providers.py의 GeminiProvider/ClaudeProvider가 각자
자기 SDK 형식(FunctionDeclaration vs input_schema)으로 변환해서 쓴다 —
"read_daily_note"/"read_wiki_page"가 뭘 하는 도구인지는 여기 한 곳에만
적혀있다.

실제 파일 읽기는 obsidian_writer.py/wiki_reader.py에 있고, 여기서는 그 결과를
LLM에게 돌려줄 문자열로 포장하는 역할만 한다. execute_tool()은 절대 예외를
밖으로 던지지 않는다 — 실패도 LLM이 읽고 반응할 수 있는 텍스트 결과로 돌려줘야
tool-use 루프가 안 끊긴다.
"""
from typing import Any, Dict

from obsidian_writer import read_daily_note
from wiki_reader import read_wiki_page

# Claude의 input_schema, Gemini의 parameters_json_schema 둘 다 이 JSON Schema
# 형식을 그대로 받아들인다.
TOOL_SPECS = [
    {
        "name": "read_daily_note",
        "description": (
            "특정 날짜의 옵시디언 Daily Note(그날 하루를 정리한 일기)를 읽는다. "
            "사용자가 특정 과거 날짜에 뭘 했는지, 그날 일기 내용이 뭔지 물어볼 때 사용한다."
        ),
        "parameters": {
            "type": "object",
            "properties": {
                "date": {
                    "type": "string",
                    "description": "YYYY-MM-DD 형식의 날짜 (예: 2026-08-15)",
                }
            },
            "required": ["date"],
        },
    },
    {
        "name": "read_wiki_page",
        "description": (
            "LLM Wiki의 특정 페이지를 읽는다. 사용자 메시지에 그대로 등장하지 않는 "
            "이름(별명 등)이나, 위키 카테고리/구조 자체에 대한 질문에 쓴다. 경로는 "
            "위키 루트 기준 상대경로다 (예: people/정승구.md, index.md). "
            "정확한 경로를 모르면 짐작해서 바로 부르지 말고, 먼저 index.md를 읽어 "
            "전체 카테고리(people/places/work/health/goals/reflections/schedule)와 "
            "페이지 목록을 확인한 뒤 원하는 페이지를 다시 읽어라."
        ),
        "parameters": {
            "type": "object",
            "properties": {
                "path": {
                    "type": "string",
                    "description": "위키 루트 기준 상대경로 (예: people/정승구.md)",
                }
            },
            "required": ["path"],
        },
    },
]


def execute_tool(name: str, args: Dict[str, Any]) -> str:
    try:
        if name == "read_daily_note":
            content = read_daily_note(args["date"])
            return content if content is not None else f"{args['date']} 날짜의 Daily Note가 없습니다."
        if name == "read_wiki_page":
            content = read_wiki_page(args["path"])
            return content if content is not None else f"'{args['path']}' 위키 페이지가 없습니다."
        return f"알 수 없는 도구입니다: {name}"
    except Exception as e:
        return f"도구 실행 중 오류가 발생했습니다: {e}"
