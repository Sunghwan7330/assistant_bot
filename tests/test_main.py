"""
main.warn_if_llm_api_key_missing — LLM_PROVIDER에 따라 실제로 쓰이는 키만
검사하는지 확인한다. 예전엔 GEMINI_API_KEY만 체크해서 LLM_PROVIDER=claude로
정상 구성했을 때도 오탐 경고가 떴다.
"""
import main


class _FakeLogger:
    def __init__(self):
        self.warnings = []

    def warning(self, msg):
        self.warnings.append(msg)


def test_no_warning_when_gemini_provider_has_key(monkeypatch):
    monkeypatch.setattr(main, "LLM_PROVIDER", "gemini")
    monkeypatch.setattr(main, "GEMINI_API_KEY", "real-key")
    fake_logger = _FakeLogger()
    monkeypatch.setattr(main, "logger", fake_logger)

    main.warn_if_llm_api_key_missing()

    assert fake_logger.warnings == []


def test_warns_when_gemini_provider_missing_key(monkeypatch):
    monkeypatch.setattr(main, "LLM_PROVIDER", "gemini")
    monkeypatch.setattr(main, "GEMINI_API_KEY", "")
    fake_logger = _FakeLogger()
    monkeypatch.setattr(main, "logger", fake_logger)

    main.warn_if_llm_api_key_missing()

    assert len(fake_logger.warnings) == 1
    assert "GEMINI_API_KEY" in fake_logger.warnings[0]


def test_no_warning_when_claude_provider_has_key_even_without_gemini_key(monkeypatch):
    # 이게 핵심 회귀 케이스: LLM_PROVIDER=claude로 정상 구성했는데
    # GEMINI_API_KEY가 비어있다는 이유만으로 오탐 경고가 뜨면 안 된다.
    monkeypatch.setattr(main, "LLM_PROVIDER", "claude")
    monkeypatch.setattr(main, "GEMINI_API_KEY", "")
    monkeypatch.setattr(main, "ANTHROPIC_API_KEY", "real-key")
    fake_logger = _FakeLogger()
    monkeypatch.setattr(main, "logger", fake_logger)

    main.warn_if_llm_api_key_missing()

    assert fake_logger.warnings == []


def test_warns_when_claude_provider_missing_key(monkeypatch):
    monkeypatch.setattr(main, "LLM_PROVIDER", "claude")
    monkeypatch.setattr(main, "ANTHROPIC_API_KEY", "")
    fake_logger = _FakeLogger()
    monkeypatch.setattr(main, "logger", fake_logger)

    main.warn_if_llm_api_key_missing()

    assert len(fake_logger.warnings) == 1
    assert "ANTHROPIC_API_KEY" in fake_logger.warnings[0]
