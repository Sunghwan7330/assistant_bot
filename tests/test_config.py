from app.config import get_prompt


def test_get_prompt_reads_existing_prompt_file():
    # 리포에 실제로 존재하는 prompts/persona.md를 읽어온다.
    content = get_prompt("persona")
    assert content != ""


def test_get_prompt_returns_empty_string_for_missing_file():
    assert get_prompt("존재하지_않는_프롬프트") == ""
