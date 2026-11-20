from app import llm_providers
from app.llm_providers import GeminiProvider, ClaudeProvider, get_provider


def test_get_provider_defaults_to_gemini(monkeypatch):
    monkeypatch.setattr(llm_providers, "LLM_PROVIDER", "gemini")
    assert isinstance(get_provider(), GeminiProvider)


def test_get_provider_returns_claude_when_configured(monkeypatch):
    monkeypatch.setattr(llm_providers, "LLM_PROVIDER", "claude")
    assert isinstance(get_provider(), ClaudeProvider)


def test_get_provider_falls_back_to_gemini_for_unknown_value(monkeypatch):
    # 오타/미지원 값이 들어와도 조용히 죽지 않고 기본값(gemini)으로 폴백한다.
    monkeypatch.setattr(llm_providers, "LLM_PROVIDER", "unknown-provider")
    assert isinstance(get_provider(), GeminiProvider)


def test_gemini_provider_unavailable_without_api_key(monkeypatch):
    monkeypatch.setattr(llm_providers, "GEMINI_API_KEY", "")
    assert GeminiProvider().available is False


def test_gemini_provider_available_with_api_key(monkeypatch):
    monkeypatch.setattr(llm_providers, "GEMINI_API_KEY", "test-key")
    assert GeminiProvider().available is True


def test_claude_provider_unavailable_without_api_key(monkeypatch):
    monkeypatch.setattr(llm_providers, "ANTHROPIC_API_KEY", "")
    assert ClaudeProvider().available is False


def test_claude_provider_available_with_api_key(monkeypatch):
    monkeypatch.setattr(llm_providers, "ANTHROPIC_API_KEY", "test-key")
    assert ClaudeProvider().available is True


_SAMPLE_TOOLS = [{"name": "read_daily_note", "description": "d", "parameters": {"type": "object", "properties": {}}}]


# ---- Claude generate_with_tools ----

class _FakeClaudeTextBlock:
    type = "text"

    def __init__(self, text):
        self.text = text


class _FakeClaudeToolUseBlock:
    type = "tool_use"

    def __init__(self, name, tool_input, block_id):
        self.name = name
        self.input = tool_input
        self.id = block_id


class _FakeClaudeResponse:
    def __init__(self, stop_reason, content):
        self.stop_reason = stop_reason
        self.content = content


class _FakeClaudeMessages:
    def __init__(self, responses):
        self._responses = list(responses)
        self.calls = []

    def create(self, **kwargs):
        self.calls.append(kwargs)
        return self._responses.pop(0)


class _FakeClaudeClient:
    def __init__(self, responses):
        self.messages = _FakeClaudeMessages(responses)


def test_claude_generate_with_tools_executes_tool_then_returns_final_text():
    provider = ClaudeProvider.__new__(ClaudeProvider)  # __init__ 우회, API 키 불필요
    tool_use = _FakeClaudeToolUseBlock("read_daily_note", {"date": "2026-08-15"}, "toolu_1")
    first_response = _FakeClaudeResponse("tool_use", [tool_use])
    final_response = _FakeClaudeResponse("end_turn", [_FakeClaudeTextBlock('{"response_text": "확인함"}')])
    fake_client = _FakeClaudeClient([first_response, final_response])
    provider._client = fake_client

    executed = []

    def tool_executor(name, args):
        executed.append((name, args))
        return "그날 본가에 감"

    result = provider.generate_with_tools("prompt", tools=_SAMPLE_TOOLS, tool_executor=tool_executor)

    assert result == '{"response_text": "확인함"}'
    assert executed == [("read_daily_note", {"date": "2026-08-15"})]
    assert len(fake_client.messages.calls) == 2
    second_call_messages = fake_client.messages.calls[1]["messages"]
    tool_result = second_call_messages[-1]["content"][0]
    assert tool_result == {"type": "tool_result", "tool_use_id": "toolu_1", "content": "그날 본가에 감"}


def test_claude_generate_with_tools_stops_at_max_rounds():
    provider = ClaudeProvider.__new__(ClaudeProvider)
    # 매번 tool_use만 반환해서 절대 안 끝나는 상황을 흉내낸다.
    responses = [
        _FakeClaudeResponse("tool_use", [_FakeClaudeToolUseBlock("read_daily_note", {"date": "2026-08-15"}, f"toolu_{i}")])
        for i in range(5)
    ]
    fake_client = _FakeClaudeClient(responses)
    provider._client = fake_client

    result = provider.generate_with_tools(
        "prompt", tools=_SAMPLE_TOOLS, tool_executor=lambda name, args: "결과", max_rounds=3
    )

    assert result == ""  # text 블록이 한 번도 안 나왔으니 빈 문자열
    assert len(fake_client.messages.calls) == 3  # max_rounds를 넘지 않음


# ---- Gemini generate_with_tools ----
# response.function_calls[0]은 실제로는 FunctionCall 객체 자체다 (.name/.args가
# 바로 달려있음, .function_call으로 한 번 더 안 감쌈) — 실제 API 호출로 확인함.

class _FakeGeminiFunctionCallPart:
    def __init__(self, name, args):
        self.name = name
        self.args = args


class _FakeGeminiCandidate:
    def __init__(self, content):
        self.content = content


class _FakeGeminiResponse:
    def __init__(self, function_calls, text, content="assistant-turn"):
        self.function_calls = function_calls
        self.text = text
        self.candidates = [_FakeGeminiCandidate(content)]


class _FakeGeminiModels:
    def __init__(self, responses):
        self._responses = list(responses)
        self.calls = []

    def generate_content(self, **kwargs):
        self.calls.append(kwargs)
        return self._responses.pop(0)


class _FakeGeminiClient:
    def __init__(self, responses):
        self.models = _FakeGeminiModels(responses)


def test_gemini_generate_with_tools_executes_tool_then_returns_final_text():
    provider = GeminiProvider.__new__(GeminiProvider)
    fc = _FakeGeminiFunctionCallPart("read_daily_note", {"date": "2026-08-15"})
    first_response = _FakeGeminiResponse(function_calls=[fc], text=None)
    final_response = _FakeGeminiResponse(function_calls=[], text='{"response_text": "확인함"}')
    fake_client = _FakeGeminiClient([first_response, final_response])
    provider._client = fake_client

    executed = []

    def tool_executor(name, args):
        executed.append((name, args))
        return "그날 본가에 감"

    result = provider.generate_with_tools("prompt", tools=_SAMPLE_TOOLS, tool_executor=tool_executor)

    assert result == '{"response_text": "확인함"}'
    assert executed == [("read_daily_note", {"date": "2026-08-15"})]
    assert len(fake_client.models.calls) == 2


def _function_calling_mode(call):
    tool_config = call["config"].tool_config
    return tool_config.function_calling_config.mode if tool_config else None


def test_gemini_require_tool_forces_only_the_first_round():
    # 약한 모델이 "먼저 기록을 확인하라"는 지시를 건너뛰지 못하게 첫 턴만 강제한다.
    provider = GeminiProvider.__new__(GeminiProvider)
    fc = _FakeGeminiFunctionCallPart("read_daily_note", {"date": "2026-08-15"})
    provider._client = _FakeGeminiClient([
        _FakeGeminiResponse(function_calls=[fc], text=None),
        _FakeGeminiResponse(function_calls=[], text="최종"),
    ])

    assert provider.generate_with_tools("p", _SAMPLE_TOOLS, lambda n, a: "결과", require_tool=True) == "최종"

    first, second = provider._client.models.calls
    assert str(_function_calling_mode(first)).endswith("ANY")
    assert _function_calling_mode(second) is None


def test_gemini_without_require_tool_leaves_the_choice_to_the_model():
    provider = GeminiProvider.__new__(GeminiProvider)
    provider._client = _FakeGeminiClient([_FakeGeminiResponse(function_calls=[], text="바로 답")])
    provider.generate_with_tools("p", _SAMPLE_TOOLS, lambda n, a: "")
    assert _function_calling_mode(provider._client.models.calls[0]) is None


def test_gemini_exhausted_rounds_asks_for_a_final_answer_without_tools():
    # 도구만 끄고 다시 부르면 빈 답이 왔다 — 마지막 도구 결과 턴에 "지금 답하라"를 붙인다.
    provider = GeminiProvider.__new__(GeminiProvider)
    fc = _FakeGeminiFunctionCallPart("read_daily_note", {"date": "2026-08-15"})
    provider._client = _FakeGeminiClient([
        _FakeGeminiResponse(function_calls=[fc], text=None),
        _FakeGeminiResponse(function_calls=[fc], text=None),
        _FakeGeminiResponse(function_calls=[], text='{"response_text": "마무리"}'),
    ])

    result = provider.generate_with_tools("p", _SAMPLE_TOOLS, lambda n, a: "결과", max_rounds=2)

    assert result == '{"response_text": "마무리"}'
    final = provider._client.models.calls[-1]
    assert str(_function_calling_mode(final)).endswith("NONE")
    assert "도구는 더 쓸 수 없습니다" in final["contents"][-1].parts[-1].text


# ---- Claude Code CLI (claude -p) ----

import json
import subprocess

import pytest

from app.llm_providers import ClaudeCliError, ClaudeCliProvider


def _cli_output(result="응답", is_error=False, subtype="success", **extra):
    return json.dumps({"type": "result", "subtype": subtype, "is_error": is_error,
                       "result": result, "num_turns": 1, **extra}, ensure_ascii=False)


class _FakeRun:
    """subprocess.run 대체 — 받은 인자를 기록하고 정해둔 CompletedProcess를 돌려준다."""

    def __init__(self, stdout="", returncode=0, stderr="", raise_timeout=False):
        self.stdout, self.returncode, self.stderr = stdout, returncode, stderr
        self.raise_timeout = raise_timeout
        self.cmd = None
        self.kwargs = None

    def __call__(self, cmd, **kwargs):
        self.cmd, self.kwargs = cmd, kwargs
        if self.raise_timeout:
            raise subprocess.TimeoutExpired(cmd, kwargs.get("timeout"))
        return subprocess.CompletedProcess(cmd, self.returncode, self.stdout, self.stderr)

    def arg_after(self, flag):
        return self.cmd[self.cmd.index(flag) + 1]


def _cli_provider(monkeypatch, fake_run):
    monkeypatch.setattr(llm_providers.subprocess, "run", fake_run)
    provider = ClaudeCliProvider.__new__(ClaudeCliProvider)
    provider._cli_path = "/fake/claude"
    return provider


def test_get_provider_returns_claude_cli_when_configured(monkeypatch):
    monkeypatch.setattr(llm_providers, "LLM_PROVIDER", "claude_cli")
    assert isinstance(get_provider(), ClaudeCliProvider)


def test_claude_cli_provider_unavailable_when_binary_missing(monkeypatch, tmp_path):
    monkeypatch.setattr(llm_providers, "CLAUDE_CLI_PATH", "claude")
    monkeypatch.setattr(llm_providers.shutil, "which", lambda _: None)
    monkeypatch.setattr(llm_providers.Path, "home", lambda: tmp_path)
    assert ClaudeCliProvider().available is False


def test_claude_cli_provider_finds_default_install_location_outside_path(monkeypatch, tmp_path):
    # cron/systemd로 띄우면 PATH에 ~/.local/bin이 없을 수 있다.
    binary = tmp_path / ".local" / "bin" / "claude"
    binary.parent.mkdir(parents=True)
    binary.write_text("#!/bin/sh\n")
    binary.chmod(0o755)
    monkeypatch.setattr(llm_providers, "CLAUDE_CLI_PATH", "claude")
    monkeypatch.setattr(llm_providers.shutil, "which", lambda _: None)
    monkeypatch.setattr(llm_providers.Path, "home", lambda: tmp_path)
    provider = ClaudeCliProvider()
    assert provider.available is True
    assert provider._cli_path == str(binary)


def test_claude_cli_generate_text_sends_prompt_on_stdin_without_api_key(monkeypatch):
    monkeypatch.setenv("ANTHROPIC_API_KEY", "sk-should-not-leak")
    fake_run = _FakeRun(stdout=_cli_output("일기 본문"))
    provider = _cli_provider(monkeypatch, fake_run)

    assert provider.generate_text("프롬프트 원문") == "일기 본문"

    # 인자로 넘기고 stdin을 열어두면 CLI가 3초간 입력을 기다린다.
    assert fake_run.kwargs["input"] == "프롬프트 원문"
    assert "프롬프트 원문" not in fake_run.cmd
    # 키가 남아 있으면 CLI가 구독 대신 API 키로 인증한다.
    assert "ANTHROPIC_API_KEY" not in fake_run.kwargs["env"]
    assert fake_run.kwargs["timeout"] == llm_providers.CLAUDE_CLI_TIMEOUT
    assert fake_run.arg_after("--output-format") == "json"
    assert fake_run.arg_after("--tools") == ""
    assert fake_run.arg_after("--setting-sources") == ""
    assert "--no-session-persistence" in fake_run.cmd
    assert "--strict-mcp-config" in fake_run.cmd
    # 레포 안에서 돌면 AGENTS.md가 봇 컨텍스트에 섞인다.
    assert fake_run.kwargs["cwd"] != str(llm_providers.PROJECT_ROOT)


def test_claude_cli_error_with_exit_code_zero_raises(monkeypatch):
    # claude -p는 429 같은 API 오류에도 exit 0으로 끝난다. 이걸 성공으로 받으면
    # 오류 문장이 정상 일기로 저장돼 기존 일기를 덮어쓴다.
    fake_run = _FakeRun(stdout=_cli_output("You've hit your session limit", is_error=True,
                                           subtype="success", api_error_status=429))
    provider = _cli_provider(monkeypatch, fake_run)
    with pytest.raises(ClaudeCliError, match="429"):
        provider.generate_text("p")


@pytest.mark.parametrize("fake_run", [
    _FakeRun(stdout=_cli_output("", subtype="error_max_turns"), returncode=1),
    _FakeRun(stdout="", returncode=1, stderr="Invalid API key"),
    _FakeRun(stdout="not json at all"),
    _FakeRun(raise_timeout=True),
])
def test_claude_cli_failures_raise(monkeypatch, fake_run):
    provider = _cli_provider(monkeypatch, fake_run)
    with pytest.raises(ClaudeCliError):
        provider.generate_text("p")


def test_claude_cli_generate_with_tools_wires_bot_tools_through_mcp(monkeypatch):
    monkeypatch.setattr(llm_providers, "CLAUDE_CLI_TOOLS", "mcp")
    fake_run = _FakeRun(stdout=_cli_output('{"response_text": "ok"}'))
    provider = _cli_provider(monkeypatch, fake_run)

    def executor(name, args):  # MCP 서버 프로세스가 실행하므로 여기선 불리면 안 된다
        raise AssertionError("tool_executor는 부모 프로세스에서 호출되지 않는다")

    tools = [{"name": "read_daily_note", "description": "d", "parameters": {}},
             {"name": "search_memory", "description": "d", "parameters": {}}]
    assert provider.generate_with_tools("p", tools, executor, max_rounds=3) == '{"response_text": "ok"}'

    assert fake_run.arg_after("--tools") == ""  # 내장 도구(Bash/Read/...)는 하나도 안 준다
    assert fake_run.arg_after("--max-turns") == "3"
    assert fake_run.arg_after("--allowedTools") == "mcp__bot__read_daily_note,mcp__bot__search_memory"
    server = json.loads(fake_run.arg_after("--mcp-config"))["mcpServers"]["bot"]
    assert server["args"] == ["-m", "app.mcp_tool_server"]
    assert server["env"]["PYTHONPATH"] == str(llm_providers.PROJECT_ROOT)
    assert server["env"]["LOG_DIR"] == llm_providers.os.path.abspath(llm_providers.LOG_DIR)


def test_claude_cli_logs_every_call_with_turns_and_timing(monkeypatch):
    # 한 턴짜리 호출도 남아야 어느 provider가 처리했는지 로그로 확인할 수 있다.
    fake_run = _FakeRun(stdout=_cli_output("ok", duration_api_ms=2500))
    provider = _cli_provider(monkeypatch, fake_run)
    infos = []
    monkeypatch.setattr(llm_providers.logger, "info", infos.append)

    provider.generate_text("p")

    assert len(infos) == 1
    assert infos[0].startswith("[ClaudeCliProvider]")
    assert "1턴" in infos[0] and "api 2.5s" in infos[0]


def test_claude_cli_failure_does_not_log_success_line(monkeypatch):
    fake_run = _FakeRun(stdout=_cli_output("limit", is_error=True))
    provider = _cli_provider(monkeypatch, fake_run)
    infos = []
    monkeypatch.setattr(llm_providers.logger, "info", infos.append)

    with pytest.raises(ClaudeCliError):
        provider.generate_text("p")
    assert infos == []


def _stream_output(*events, result='{"response_text": "ok"}'):
    lines = [json.dumps(e, ensure_ascii=False) for e in events]
    return "\n".join([*lines, _cli_output(result)])


def test_claude_cli_builtin_mode_reads_vault_directly(monkeypatch, tmp_path):
    vault = tmp_path / "vault"
    for d in ("wiki", "Daily Notes", "raw", "imports"):
        (vault / d).mkdir(parents=True)
    monkeypatch.setattr(llm_providers, "CLAUDE_CLI_TOOLS", "builtin")
    monkeypatch.setattr(llm_providers, "OBSIDIAN_VAULT_PATH", str(vault))
    monkeypatch.setattr(llm_providers, "WIKI_DIR", str(vault / "wiki"))
    fake_run = _FakeRun(stdout=_stream_output())
    provider = _cli_provider(monkeypatch, fake_run)

    def executor(name, args):
        raise AssertionError("builtin 모드에선 bot_tools를 쓰지 않는다")

    assert provider.generate_with_tools("p", [{"name": "search_memory"}], executor) == '{"response_text": "ok"}'

    cmd = fake_run.cmd
    assert fake_run.arg_after("--tools") == "Read,Grep,Glob"  # 쓰기·실행 도구 없음
    # 볼트 밖 읽기를 막는 두 플래그. 빠지면 레포 .env 같은 파일까지 읽힌다.
    assert "--restricted" in cmd
    assert fake_run.arg_after("--permission-prompts") == "none"
    assert "--allowedTools" not in cmd and "--mcp-config" not in cmd
    start = cmd.index("--add-dir") + 1
    read_dirs = cmd[start:start + 3]
    assert read_dirs == [str(vault / "wiki"), str(vault / "Daily Notes"), str(vault / "raw")]
    assert str(vault) not in read_dirs and str(vault / "imports") not in cmd  # 루트·카톡 원본은 안 연다
    assert fake_run.arg_after("--output-format") == "stream-json"
    system_prompt = fake_run.arg_after("--system-prompt")
    assert f"`Daily Notes/…` → `{vault}/Daily Notes/…`" in system_prompt
    assert f"`wiki/…` → `{vault}/wiki/…`" in system_prompt
    assert "{vault_dir}" not in system_prompt and "{wiki_dir}" not in system_prompt


def test_claude_cli_builtin_mode_logs_tool_calls_and_failures(monkeypatch, tmp_path):
    (tmp_path / "wiki").mkdir()
    monkeypatch.setattr(llm_providers, "CLAUDE_CLI_TOOLS", "builtin")
    monkeypatch.setattr(llm_providers, "OBSIDIAN_VAULT_PATH", str(tmp_path))
    monkeypatch.setattr(llm_providers, "WIKI_DIR", str(tmp_path / "wiki"))
    fake_run = _FakeRun(stdout=_stream_output(
        {"type": "system", "subtype": "init"},
        {"type": "assistant", "message": {"content": [
            {"type": "text", "text": "찾아볼게"},
            {"type": "tool_use", "name": "Read", "input": {"file_path": f"{tmp_path}/wiki/people/홍길동.md"}},
        ]}},
        {"type": "user", "message": {"content": [
            {"type": "tool_result", "content": "/etc/passwd is outside ...", "is_error": True},
        ]}},
    ))
    provider = _cli_provider(monkeypatch, fake_run)
    infos, warnings = [], []
    monkeypatch.setattr(llm_providers.logger, "info", infos.append)
    monkeypatch.setattr(llm_providers.logger, "warning", warnings.append)

    provider.generate_with_tools("p", [], lambda n, a: "")

    tool_lines = [l for l in infos if l.startswith("[CLI Tool]")]
    assert tool_lines == ['[CLI Tool] Read {"file_path": "wiki/people/홍길동.md"}']  # 볼트 경로는 줄여서
    assert warnings and "outside" in warnings[0]
    assert infos[-1].startswith("[ClaudeCliProvider]")
