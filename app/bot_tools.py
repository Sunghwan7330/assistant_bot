"""
Gemini/Claude 양쪽 provider가 공유하는 tool 정의 + 실행 디스패처.

한 번만 정의해두고 llm_providers.py의 GeminiProvider/ClaudeProvider가 각자
자기 SDK 형식(FunctionDeclaration vs input_schema)으로 변환해서 쓴다 —
"read_daily_note"/"read_wiki_page"/"search_memory"가 뭘 하는 도구인지는 여기
한 곳에만 적혀있다.

grep_records / read_record / list_records는 기록 보관소(위키·Daily Notes·raw)를
줄 단위로 훑는 범용 도구다 — Claude CLI의 Grep/Read/Glob에 해당한다. 앞의 세 도구만으로는
"한 편·한 장·키워드 하나"밖에 볼 수 없어서 모델이 기록을 탐색하지 못했다
(app/record_reader.py 독스트링 참고).

실제 파일 읽기는 obsidian_writer.py/wiki_reader.py에 있고, 여기서는 그 결과를
LLM에게 돌려줄 문자열로 포장하는 역할만 한다. execute_tool()은 절대 예외를
밖으로 던지지 않는다 — 실패도 LLM이 읽고 반응할 수 있는 텍스트 결과로 돌려줘야
tool-use 루프가 안 끊긴다.
"""
from typing import Any, Dict

from app.logger import logger
from app.obsidian_writer import read_daily_note, search_daily_notes
from app.record_reader import grep_records, list_records, read_record
from app.wiki_reader import read_wiki_page, search_wiki_content

# 로그 한 줄에 남길 도구 결과 미리보기 길이. 위키 페이지 전문이 그대로 들어오면
# 로그 파일이 대화 내용으로 뒤덮이므로 앞부분만 남긴다.
_RESULT_PREVIEW_CHARS = 120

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
    {
        "name": "search_memory",
        "description": (
            "과거 기록 전체를 키워드로 검색한다. 사용자가 날짜나 정확한 이름을 모른 채 "
            "과거를 물어볼 때 쓴다 (예: \"지난번에 간 그 식당 어디였지?\", \"요즘 뭐 하고 지냈지?\"). "
            "LLM Wiki를 먼저 찾고, 거기서 한 건도 안 나오면 Daily Note를 대신 검색해 준다 — "
            "어느 쪽에서 찾았는지는 결과에 [위키]/[일기]로 표시된다. "
            "키워드는 반드시 명사 형태로 넣어라 (\"식당\", \"천미향\", \"운동\", \"영화\"). "
            "조사가 붙은 형태는 같이 잡히지만 어미가 바뀐 형태(\"먹었다\" vs \"먹음\")는 못 잡는다. "
            "결과에 나온 페이지 경로나 날짜로 더 자세한 내용이 필요하면 "
            "read_wiki_page / read_daily_note로 이어서 읽어라."
        ),
        "parameters": {
            "type": "object",
            "properties": {
                "keyword": {
                    "type": "string",
                    "description": "검색할 명사 키워드 (예: 식당, 천미향, 운동)",
                }
            },
            "required": ["keyword"],
        },
    },
    {
        "name": "grep_records",
        "description": (
            "기록 보관소에서 정규식(또는 단어)에 맞는 줄을 찾는다. 결과는 `경로:줄번호: 내용`. "
            "Daily Notes/raw는 최근 날짜부터 나온다. 여러 표현을 한 번에 찾으려면 |로 묶어라 "
            "(예: \"발치|사랑니\", \"턱걸이|풀업\"). 찾은 줄의 앞뒤가 더 필요하면 read_record로 "
            "그 파일의 해당 줄 근처를 읽어라."
        ),
        "parameters": {
            "type": "object",
            "properties": {
                "pattern": {"type": "string", "description": "정규식 또는 단어 (대소문자 무시)"},
                "path": {
                    "type": "string",
                    "description": (
                        "찾을 범위. \"wiki\", \"Daily Notes\", \"raw\" 중 하나 또는 그 하위 경로 "
                        "(예: \"wiki/people\", \"wiki/health/운동.md\"). 기본은 \"wiki\"."
                    ),
                },
            },
            "required": ["pattern"],
        },
    },
    {
        "name": "read_record",
        "description": (
            "기록 보관소의 파일 하나를 줄 번호와 함께 읽는다 (한 번에 최대 300줄). "
            "경로는 보관소 기준 (예: \"wiki/people/전학봉.md\", \"Daily Notes/2026-11-30.md\", "
            "\"raw/2026-11-30.md\")."
        ),
        "parameters": {
            "type": "object",
            "properties": {
                "path": {"type": "string", "description": "보관소 기준 파일 경로"},
                "start_line": {"type": "integer", "description": "몇 번째 줄부터 읽을지 (기본 1)"},
            },
            "required": ["path"],
        },
    },
    {
        "name": "list_records",
        "description": "기록 보관소 폴더의 파일·하위 폴더 목록을 본다 (예: \"wiki/people\", \"wiki/health\").",
        "parameters": {
            "type": "object",
            "properties": {
                "path": {"type": "string", "description": "\"wiki\", \"Daily Notes\", \"raw\" 또는 그 하위 폴더"},
            },
            "required": ["path"],
        },
    },
]


def _search_memory(keyword: str) -> str:
    """
    위키 우선 + Daily Notes 폴백. "위키에 매칭이 0건일 때만" 일기를 뒤진다.

    폴백 판정을 LLM이 아니라 여기서(코드로) 하는 이유: tool 라운드를 하나도 더 쓰지
    않고(max_rounds 여유 유지), 같은 질문이면 항상 같은 경로를 타서 재현·테스트가
    되기 때문이다. "0건"이라는 기계적 기준으로 충분한 이유는, 폴백이 실제로 필요한
    상황이 대부분 0건 상황이기 때문 — 위키는 새벽 2시 compile 기준이라 오늘·어제 일이
    아직 안 들어가 있다. 반대로 위키에서 뭔가 걸렸는데 더 자세히 알고 싶은 경우는,
    결과에 이미 날짜가 박혀 있으니 LLM이 read_daily_note로 이어가면 된다.
    """
    keyword = (keyword or "").strip()
    if not keyword:
        return "검색할 키워드가 비어 있습니다. 명사 키워드를 넣어서 다시 호출하세요."

    wiki_hits = search_wiki_content(keyword)
    if wiki_hits:
        lines = "\n".join(f"[위키] {h['path']}: {h['line']}" for h in wiki_hits)
        return f"'{keyword}' 위키 검색 결과 {len(wiki_hits)}건:\n{lines}"

    note_hits = search_daily_notes(keyword)
    if note_hits:
        lines = "\n".join(f"[일기] {h['date']}: {h['line']}" for h in note_hits)
        return (
            f"'{keyword}'(으)로 위키에선 찾은 게 없어 Daily Note를 대신 검색했습니다. "
            f"{len(note_hits)}건:\n{lines}"
        )

    return f"'{keyword}'에 대한 기록을 위키와 Daily Note 어디에서도 찾지 못했습니다."


def execute_tool(name: str, args: Dict[str, Any]) -> str:
    """
    도구 호출 한 건을 실행하고 결과 문자열을 돌려준다. 실행은 _dispatch가 하고 여기서는
    로그만 씌운다.

    로그가 필요한 이유: 도구 호출은 LLM이 프롬프트 안에서 알아서 결정하는 일이라
    바깥에서는 보이지 않는다. 로깅이 없던 동안에는 세 도구가 실제로 쓰이긴 하는지,
    어떤 키워드로 검색해서 뭘 찾았는지(혹은 못 찾았는지)를 로그로 확인할 방법이 전혀
    없어서, tool-use 관련 프롬프트를 고쳐도 효과를 판정할 수 없었다.
    """
    result = _dispatch(name, args)
    preview = result[:_RESULT_PREVIEW_CHARS].replace("\n", " ")
    suffix = "…" if len(result) > _RESULT_PREVIEW_CHARS else ""
    logger.info(f"[Tool] {name}({args}) -> {len(result)}자: {preview}{suffix}")
    return result


def _dispatch(name: str, args: Dict[str, Any]) -> str:
    try:
        if name == "read_daily_note":
            content = read_daily_note(args["date"])
            return content if content is not None else f"{args['date']} 날짜의 Daily Note가 없습니다."
        if name == "read_wiki_page":
            # grep_records 등 보관소 도구는 "wiki/people/x.md"처럼 보관소 기준 경로를 쓰고 이
            # 도구는 위키 기준 경로를 쓴다. 모델이 앞쪽 결과의 경로를 그대로 넘기면 매번
            # "없음"이 나서(2026-12-02 재생에서 같은 페이지를 세 번 실패) 둘 다 받는다.
            path = args["path"].strip()
            if path.startswith("wiki/"):
                path = path[len("wiki/"):]
            content = read_wiki_page(path)
            return content if content is not None else (
                f"'{args['path']}' 위키 페이지가 없습니다. list_records(\"wiki/people\")처럼 "
                "폴더 목록을 보거나 grep_records로 이름을 찾아보세요."
            )
        if name == "search_memory":
            return _search_memory(args["keyword"])
        if name == "grep_records":
            return grep_records(args["pattern"], args.get("path") or "wiki")
        if name == "read_record":
            return read_record(args["path"], args.get("start_line") or 1)
        if name == "list_records":
            return list_records(args.get("path") or "wiki")
        return f"알 수 없는 도구입니다: {name}"
    except Exception as e:
        return f"도구 실행 중 오류가 발생했습니다: {e}"
