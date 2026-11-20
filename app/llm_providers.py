"""
LLM 프로바이더 추상화. llm_engine.py는 이 모듈이 골라주는 provider의
generate_text()/generate_with_tools()만 호출하고, Gemini/Claude 각각의 SDK
세부사항은 몰라도 된다.

ClaudeCliProvider는 SDK가 아니라 로컬 `claude -p` 프로세스를 부른다 (구독
인증, 도구는 CLAUDE_CLI_TOOLS에 따라 app.mcp_tool_server를 통한 MCP 또는 CLI
내장 Read/Grep/Glob).

새 프로바이더를 추가하려면: .available, .generate_text(prompt, json_mode),
.generate_with_tools(prompt, tools, tool_executor, max_rounds)를 구현하는
클래스를 추가하고 get_provider()의 분기에 등록하면 된다. tools는
bot_tools.TOOL_SPECS 형식(JSON Schema 기반 dict 리스트) — 각 provider가
자기 SDK 형식으로 알아서 변환한다.
"""
import json
import os
import shutil
import subprocess
import sys
import tempfile
import time
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional

from google import genai
from google.genai import types as genai_types
import anthropic

from app.config import (
    GEMINI_API_KEY,
    GEMINI_MODEL,
    ANTHROPIC_API_KEY,
    CLAUDE_MODEL,
    CLAUDE_CLI_PATH,
    CLAUDE_CLI_MODEL,
    CLAUDE_CLI_TIMEOUT,
    CLAUDE_CLI_TOOLS,
    LLM_PROVIDER,
    LOG_DIR,
    OBSIDIAN_VAULT_PATH,
    PROJECT_ROOT,
    WIKI_DIR,
    get_prompt,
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
        max_rounds: int = 3,
        require_tool: bool = False,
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

        # require_tool이면 첫 턴만 도구 호출을 강제한다(mode="ANY"). Flash-Lite는 "먼저 기록을
        # 확인하라"는 프롬프트를 실행마다 따르기도 하고 안 따르기도 했다(2026-12-03 재생: 같은
        # 프롬프트로 15건 중 11건 → 3건). 둘째 턴부터는 모델이 알아서 정한다.
        first_config = genai_types.GenerateContentConfig(
            tools=[genai_tool],
            tool_config=genai_types.ToolConfig(
                function_calling_config=genai_types.FunctionCallingConfig(mode="ANY")
            ),
            automatic_function_calling=genai_types.AutomaticFunctionCallingConfig(disable=True),
        ) if require_tool else config

        response = None
        for round_no in range(max_rounds):
            response = self._client.models.generate_content(
                model=GEMINI_MODEL,
                contents=contents,
                config=first_config if round_no == 0 else config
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

        # 상한을 다 썼는데 모델이 아직 도구를 부르고 있으면 response.text는 None이다 —
        # 그대로 돌려주면 JSON 파싱이 실패해 같은 탐색을 처음부터 다시 한다. 도구를 끈
        # 채로 한 번 더 불러서, 지금까지 읽은 것으로 답을 내게 한다.
        logger.warning(f"[GeminiProvider] tool-use 루프가 max_rounds({max_rounds})를 다 써서 도구 없이 답을 받음")
        # 도구만 끄면 빈 답이 온다(2026-12-02 실측). 마지막 도구 결과 턴에 지시를 덧붙인다 —
        # user 턴을 하나 더 만들면 user가 두 번 연달아 와서 거부될 수 있다.
        contents[-1].parts.append(genai_types.Part.from_text(
            text="도구는 더 쓸 수 없습니다. 지금까지 확인한 내용만으로 처음 지시된 형식의 최종 답을 작성하세요."
        ))
        final = self._client.models.generate_content(
            model=GEMINI_MODEL,
            contents=contents,
            config=genai_types.GenerateContentConfig(
                tools=[genai_tool],
                tool_config=genai_types.ToolConfig(
                    function_calling_config=genai_types.FunctionCallingConfig(mode="NONE")
                ),
                automatic_function_calling=genai_types.AutomaticFunctionCallingConfig(disable=True),
            ),
        )
        return final.text or ""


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
        max_rounds: int = 3,
        require_tool: bool = False,
    ) -> str:
        claude_tools = [
            {"name": t["name"], "description": t["description"], "input_schema": t["parameters"]}
            for t in tools
        ]
        messages = [{"role": "user", "content": prompt}]

        response = None
        for round_no in range(max_rounds):
            # require_tool: 첫 턴만 도구 호출 강제 (GeminiProvider와 같은 이유).
            extra = {"tool_choice": {"type": "any"}} if require_tool and round_no == 0 else {}
            response = self._client.messages.create(
                model=CLAUDE_MODEL,
                max_tokens=16000,
                tools=claude_tools,
                messages=messages,
                **extra,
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



class ClaudeCliError(RuntimeError):
    """claude -p 호출이 실패했다. 종료 코드가 0이어도 이걸 던질 수 있다."""


# MCP 서버 이름. CLI 안에서 도구 이름은 mcp__<서버>__<도구>가 된다.
_CLI_MCP_SERVER = "bot"
# CLI 작업 디렉토리. 레포 안에서 돌리면 AGENTS.md(개발 문서)가 봇의 컨텍스트에
# 섞여 들어가므로 비어 있는 별도 디렉토리를 쓴다. 고정 경로인 이유: CLI가 cwd별로
# ~/.claude.json에 프로젝트 항목을 남겨서, 매번 새 임시 디렉토리면 그게 쌓인다.
_CLI_WORKDIR = os.path.join(tempfile.gettempdir(), "telegram_assistant_bot_claude_cli")
# Claude Code 기본 시스템 프롬프트(코딩 에이전트용)를 대체한다. 봇의 실제 지침은
# 지금까지처럼 전부 user 턴의 프롬프트(app/prompts/*.md)에 있다.
_CLI_SYSTEM_PROMPT = (
    "너는 개인 비서 텔레그램 봇의 언어 모델 백엔드다. 사용자 턴의 지시를 그대로 따르고, "
    "지시된 형식의 결과물만 출력한다. 도구가 주어지면 지시에 필요할 때만 쓴다."
)
# CLAUDE_CLI_TOOLS=builtin일 때 CLI에 주는 내장 도구. 전부 읽기 전용이다 — 저장은
# 지금처럼 봇이 JSON을 받아서 한다(검증·덮어쓰기 방지가 코드에 있으므로).
_CLI_BUILTIN_TOOLS = "Read,Grep,Glob"
# builtin 모드는 맥락을 직접 찾아 읽으므로 턴이 많다. llm_engine이 넘기는
# max_rounds(3)는 MCP 도구 기준이라 여기선 쓰지 않는다.
_CLI_BUILTIN_MAX_TURNS = 15
# 자식 프로세스에서 지우는 환경변수. .env를 읽은 봇 프로세스엔 ANTHROPIC_API_KEY가
# 들어 있고, CLI는 이 값이 있으면 구독(OAuth) 대신 API 키로 인증한다 — 이 provider를
# 쓰는 이유 자체가 사라진다(실제로 이 키는 크레딧 0이라 전부 400이 난다).
_CLI_STRIPPED_ENV = ("ANTHROPIC_API_KEY",)


def _resolve_cli_path(configured: str) -> Optional[str]:
    found = shutil.which(configured)
    if found:
        return found
    if configured == "claude":
        fallback = Path.home() / ".local" / "bin" / "claude"
        if fallback.is_file() and os.access(fallback, os.X_OK):
            return str(fallback)
    return None


def _vault_read_dirs() -> List[str]:
    """
    builtin 모드에서 CLI가 읽을 수 있는 디렉토리. 볼트 루트가 아니라 이 셋만 연다 —
    루트엔 볼트 자체의 AGENTS.md(위키 운영 지침)와 카톡 원본(imports/)이 있다.
    없는 디렉토리는 뺀다.
    """
    vault = os.path.abspath(OBSIDIAN_VAULT_PATH)
    dirs = [os.path.abspath(WIKI_DIR), os.path.join(vault, "Daily Notes"), os.path.join(vault, "raw")]
    return [d for d in dirs if os.path.isdir(d)]


def _builtin_system_prompt() -> str:
    guide = get_prompt("cli_vault_guide")
    guide = guide.replace("{vault_dir}", os.path.abspath(OBSIDIAN_VAULT_PATH).rstrip("/"))
    guide = guide.replace("{wiki_dir}", os.path.abspath(WIKI_DIR).rstrip("/"))
    return f"{_CLI_SYSTEM_PROMPT}\n\n{guide}"


def _log_cli_tool_uses(stdout: str) -> None:
    """
    stream-json 출력에서 도구 호출과 실패한 결과를 한 줄씩 로그로 남긴다. builtin
    모드에선 bot_tools.execute_tool의 [Tool] 로그가 없으므로, 모델이 무엇을 읽었는지
    볼 수 있는 곳은 여기뿐이다.
    """
    vault_prefix = os.path.abspath(OBSIDIAN_VAULT_PATH).rstrip("/") + "/"
    for line in stdout.splitlines():
        try:
            event = json.loads(line)
        except ValueError:
            continue
        if not isinstance(event, dict) or event.get("type") not in ("assistant", "user"):
            continue
        content = (event.get("message") or {}).get("content")
        if not isinstance(content, list):
            continue
        for block in content:
            if not isinstance(block, dict):
                continue
            if block.get("type") == "tool_use":
                args = json.dumps(block.get("input"), ensure_ascii=False).replace(vault_prefix, "")
                logger.info(f"[CLI Tool] {block.get('name')} {args[:200]}")
            elif block.get("type") == "tool_result" and block.get("is_error"):
                logger.warning(f"[CLI Tool] 실패: {str(block.get('content'))[:200]}")


def _parse_cli_result(proc: subprocess.CompletedProcess) -> Dict[str, Any]:
    """
    `claude -p --output-format json`의 결과를 검사해서, 성공일 때만 그 dict를 돌려준다.

    종료 코드만 보면 안 된다: claude -p는 API 오류(429 "You've hit your session
    limit" 등)에도 0으로 끝나고 오류 문장을 result에 담는다(2026-09-12 위키 compile이
    이걸로 조용히 죽었다). 텍스트를 그대로 받았다면 그 문장이 is_fallback=False인
    정상 일기로 반환돼 기존 일기를 덮어썼을 것이다. 그래서 is_error/subtype을 보고
    예외를 던진다 — 그래야 _with_retries와 각 호출부의 폴백이 평소처럼 작동한다.
    """
    stdout = (proc.stdout or "").strip()
    data = None
    for candidate in (stdout, stdout.splitlines()[-1] if stdout else ""):
        try:
            data = json.loads(candidate)
            break
        except ValueError:
            continue
    if not isinstance(data, dict):
        stderr_tail = (proc.stderr or "").strip()[-300:]
        raise ClaudeCliError(f"CLI 출력을 읽을 수 없음 (exit {proc.returncode}): {stderr_tail or stdout[:300]}")

    if data.get("is_error") or data.get("subtype") != "success" or proc.returncode != 0:
        raise ClaudeCliError(
            f"CLI 오류 (exit {proc.returncode}, subtype={data.get('subtype')}, "
            f"api_error_status={data.get('api_error_status')}): {str(data.get('result', ''))[:300]}"
        )
    if not isinstance(data.get("result"), str):
        raise ClaudeCliError("CLI 결과에 result 텍스트가 없음")
    return data


class ClaudeCliProvider:
    """
    API 대신 로컬 Claude Code CLI(`claude -p`)를 구독 인증으로 호출한다.

    프롬프트는 다른 provider와 똑같이 llm_engine이 만든 것을 stdin으로 넘긴다 —
    CLI 쪽 스킬/CLAUDE.md/설정에 지침을 두지 않는다(지침이 app/prompts와 두 곳으로
    갈라지고, 그걸 쓸지 말지를 모델이 정하게 된다). 그래서 사용자/프로젝트 설정,
    MCP, 세션 저장을 전부 끄고 빈 작업 디렉토리에서 돌린다. 2026-12-01 실측: 기동
    오버헤드 약 1.3초, 운영 프롬프트(14k 토큰) + Sonnet 응답까지 약 4.3초.

    --bare는 못 쓴다: OAuth를 읽지 않고 ANTHROPIC_API_KEY만 받는다.
    """
    def __init__(self):
        self._cli_path = _resolve_cli_path(CLAUDE_CLI_PATH)

    @property
    def available(self) -> bool:
        return self._cli_path is not None

    def _run(
        self, prompt: str, extra_args: List[str],
        system_prompt: str = _CLI_SYSTEM_PROMPT, stream: bool = False,
    ) -> Dict[str, Any]:
        """
        stream=True면 stream-json으로 받아 도구 호출을 로그로 남긴다. 마지막 줄이
        json 모드와 같은 result 객체라 _parse_cli_result는 그대로 쓴다.
        """
        output_args = ["--output-format", "stream-json", "--verbose"] if stream else ["--output-format", "json"]
        cmd = [
            self._cli_path, "-p",
            *output_args,
            "--no-session-persistence",
            "--setting-sources", "",
            "--strict-mcp-config",
            "--system-prompt", system_prompt,
            "--model", CLAUDE_CLI_MODEL,
            *extra_args,
        ]
        env = {k: v for k, v in os.environ.items() if k not in _CLI_STRIPPED_ENV}
        os.makedirs(_CLI_WORKDIR, exist_ok=True)
        started = time.monotonic()
        try:
            # 프롬프트는 반드시 stdin으로 — stdin을 열어둔 채 인자로 넘기면 CLI가
            # 입력을 3초 기다린다(실측). timeout이 지나면 subprocess.run이 죽여준다.
            proc = subprocess.run(
                cmd, input=prompt, capture_output=True, text=True, encoding="utf-8",
                timeout=CLAUDE_CLI_TIMEOUT, cwd=_CLI_WORKDIR, env=env,
            )
        except subprocess.TimeoutExpired:
            raise ClaudeCliError(f"CLI가 {CLAUDE_CLI_TIMEOUT:.0f}초 안에 끝나지 않아 중단함")
        if stream:
            _log_cli_tool_uses(proc.stdout or "")
        data = _parse_cli_result(proc)
        # 호출마다 한 줄. 한 턴에 끝난 호출은 이게 없으면 어느 provider가 처리했는지조차
        # 로그로 알 수 없다. wall은 CLI 기동 포함, api는 CLI가 보고한 모델 응답 시간 —
        # 둘의 차이가 CLI 오버헤드다(2026-12-01 실측 약 1.3초).
        logger.info(
            f"[ClaudeCliProvider] {CLAUDE_CLI_MODEL} {data.get('num_turns')}턴, "
            f"wall {time.monotonic() - started:.1f}s / api {(data.get('duration_api_ms') or 0) / 1000:.1f}s"
        )
        return data

    def generate_text(self, prompt: str, json_mode: bool = False) -> str:
        data = self._run(prompt, ["--tools", "", "--effort", "low" if json_mode else "medium"])
        return data["result"]

    def generate_with_tools(
        self,
        prompt: str,
        tools: List[Dict[str, Any]],
        tool_executor: ToolExecutor,
        max_rounds: int = 3,
        require_tool: bool = False,
    ) -> str:
        """
        도구 실행은 이 프로세스가 아니라 CLI가 띄운 app.mcp_tool_server가 한다 — 그
        서버는 bot_tools.execute_tool을 그대로 쓰므로 tool_executor는 받기만 하고
        부르지 않는다. 대신 허용 목록은 넘겨받은 tools 이름으로만 만든다.

        API provider들은 max_rounds를 다 쓰면 마지막 텍스트를 돌려주지만, CLI는
        --max-turns 초과를 오류(subtype=error_max_turns)로 끝내므로 여기선 예외가 된다.

        CLAUDE_CLI_TOOLS=builtin이면 MCP 대신 내장 Read/Grep/Glob으로 볼트를 직접
        읽게 한다 (_generate_with_builtin_tools).

        require_tool은 받기만 한다 — CLI에는 첫 턴 도구 강제 옵션이 없고, Sonnet은 프롬프트
        지시만으로 기록을 찾아본다(재생 15건 중 10건).
        """
        if CLAUDE_CLI_TOOLS == "builtin":
            return self._generate_with_builtin_tools(prompt)
        server_env = {
            "PYTHONPATH": str(PROJECT_ROOT),
            # 봇과 정확히 같은 볼트/로그 위치를 보게 한다 (.env보다 우선).
            "OBSIDIAN_VAULT_PATH": os.path.abspath(OBSIDIAN_VAULT_PATH),
            "WIKI_DIR": os.path.abspath(WIKI_DIR),
            "LOG_DIR": os.path.abspath(LOG_DIR),
        }
        mcp_config = {"mcpServers": {_CLI_MCP_SERVER: {
            "type": "stdio",
            "command": sys.executable,
            "args": ["-m", "app.mcp_tool_server"],
            "env": server_env,
        }}}
        allowed = ",".join(f"mcp__{_CLI_MCP_SERVER}__{t['name']}" for t in tools)
        data = self._run(prompt, [
            "--tools", "",
            "--effort", "low",
            "--max-turns", str(max_rounds),
            "--mcp-config", json.dumps(mcp_config, ensure_ascii=False),
            "--allowedTools", allowed,
        ])
        return data["result"]

    def _generate_with_builtin_tools(self, prompt: str) -> str:
        """
        프롬프트는 MCP 모드와 같다. 거기 나오는 MCP 도구 이름을 내장 도구로 바꿔 쓰는
        방법은 시스템 프롬프트(app/prompts/cli_vault_guide.md)가 알려준다. 그래서
        llm_engine은 어느 모드인지 몰라도 된다.

        --restricted가 읽기 범위를 작업 디렉토리와 --add-dir로 가둔다(2026-12-02 실측:
        레포 .env, 볼트 AGENTS.md, imports/ 모두 거부됨). --permission-prompts none은
        권한을 물어야 하는 호출을 묻지 않고 거부한다. 이 둘이 없으면 볼트 밖 파일을
        읽을 수 있다. --allowedTools에 Read를 넣지 않는 것도 같은 이유다 — 넣으면
        경로와 무관하게 허용된다.
        """
        read_dirs = _vault_read_dirs()
        data = self._run(prompt, [
            "--restricted",
            "--permission-prompts", "none",
            "--tools", _CLI_BUILTIN_TOOLS,
            *(["--add-dir", *read_dirs] if read_dirs else []),
            "--effort", "medium",
            "--max-turns", str(_CLI_BUILTIN_MAX_TURNS),
        ], system_prompt=_builtin_system_prompt(), stream=True)
        return data["result"]


def get_provider():
    """LLM_PROVIDER 설정값으로 프로바이더를 고른다. 아는 값이 아니면 기본값(Gemini)."""
    if LLM_PROVIDER == "claude":
        return ClaudeProvider()
    if LLM_PROVIDER == "claude_cli":
        return ClaudeCliProvider()
    return GeminiProvider()
