import llm_providers
from llm_providers import GeminiProvider, ClaudeProvider, get_provider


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
