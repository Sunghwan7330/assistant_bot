from app import config
from app.config import PROJECT_ROOT, get_prompt


def test_get_prompt_reads_existing_prompt_file():
    # 리포에 실제로 존재하는 prompts/persona.md를 읽어온다.
    content = get_prompt("persona")
    assert content != ""


def test_get_prompt_returns_empty_string_for_missing_file():
    assert get_prompt("존재하지_않는_프롬프트") == ""


def test_relative_paths_resolve_against_repo_root_not_cwd(tmp_path, monkeypatch):
    # cron은 $HOME에서 bot.sh를 띄운다. cwd 기준이었을 땐 그게 DB를 둘로 갈랐다.
    monkeypatch.chdir(tmp_path)
    assert config._root_relative("assistant.db") == str(PROJECT_ROOT / "assistant.db")
    assert config._root_relative("logs") == str(PROJECT_ROOT / "logs")


def test_absolute_paths_are_kept_as_is():
    assert config._root_relative("/var/data/bot.db") == "/var/data/bot.db"
