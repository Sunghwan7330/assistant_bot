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
