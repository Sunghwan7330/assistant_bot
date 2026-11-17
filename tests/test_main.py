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


class _FakeProvider:
    def __init__(self, available):
        self.available = available


class _InfoLogger(_FakeLogger):
    def __init__(self):
        super().__init__()
        self.infos = []

    def info(self, msg):
        self.infos.append(msg)


def test_warns_when_claude_cli_binary_missing(monkeypatch):
    monkeypatch.setattr(main, "LLM_PROVIDER", "claude_cli")
    monkeypatch.setattr(main.llm_engine, "provider", _FakeProvider(available=False))
    fake_logger = _FakeLogger()
    monkeypatch.setattr(main, "logger", fake_logger)

    main.warn_if_llm_api_key_missing()

    assert len(fake_logger.warnings) == 1
    assert "claude_cli" in fake_logger.warnings[0]


def test_no_gemini_key_warning_for_claude_cli(monkeypatch):
    # claude_cli는 키가 필요 없다 — Gemini 키가 비어 있어도 경고하면 오탐이다.
    monkeypatch.setattr(main, "LLM_PROVIDER", "claude_cli")
    monkeypatch.setattr(main, "GEMINI_API_KEY", "")
    monkeypatch.setattr(main.llm_engine, "provider", _FakeProvider(available=True))
    fake_logger = _FakeLogger()
    monkeypatch.setattr(main, "logger", fake_logger)

    main.warn_if_llm_api_key_missing()

    assert fake_logger.warnings == []


def test_log_llm_provider_names_the_actual_provider_class(monkeypatch):
    # 모르는 값은 조용히 Gemini로 떨어지므로 설정값이 아니라 실제 객체를 찍어야 한다.
    monkeypatch.setattr(main, "LLM_PROVIDER", "claude-cli-typo")
    monkeypatch.setattr(main.llm_engine, "provider", _FakeProvider(available=True))
    fake_logger = _InfoLogger()
    monkeypatch.setattr(main, "logger", fake_logger)

    main.log_llm_provider()

    assert fake_logger.infos == ["🧠 LLM provider: _FakeProvider (LLM_PROVIDER=claude-cli-typo)"]
