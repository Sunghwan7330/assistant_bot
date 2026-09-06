import os
import shutil

import pytest

from app.config import OBSIDIAN_VAULT_PATH
from app.obsidian_writer import (
    DailyNote,
    daily_note_path,
    read_daily_note,
    save_daily_note,
    save_daily_note_if_not_downgrade,
    search_daily_notes,
)

_DAILY_NOTES_DIR = os.path.join(OBSIDIAN_VAULT_PATH, "Daily Notes")


@pytest.fixture(autouse=True)
def _clean_daily_notes():
    """conftest가 OBSIDIAN_VAULT_PATH를 세션 전체에 걸쳐 임시 경로 하나로 고정해두므로,
    테스트끼리 서로 영향 안 주도록 매 테스트 전후로 Daily Notes/를 비워준다."""
    if os.path.isdir(_DAILY_NOTES_DIR):
        shutil.rmtree(_DAILY_NOTES_DIR)
    yield
    if os.path.isdir(_DAILY_NOTES_DIR):
        shutil.rmtree(_DAILY_NOTES_DIR)


def test_read_daily_note_returns_none_when_missing():
    assert read_daily_note("2026-08-15") is None


def test_read_daily_note_reads_existing_file():
    os.makedirs(_DAILY_NOTES_DIR, exist_ok=True)
    with open(os.path.join(_DAILY_NOTES_DIR, "2026-08-15.md"), "w", encoding="utf-8") as f:
        f.write("# 2026-08-15 일과 기록\n- 본가 방문")

    assert read_daily_note("2026-08-15") == "# 2026-08-15 일과 기록\n- 본가 방문"


@pytest.mark.parametrize("bad_date", ["../../etc/passwd", "2026-8-15", "not-a-date", ""])
def test_read_daily_note_rejects_malformed_date(bad_date):
    with pytest.raises(ValueError):
        read_daily_note(bad_date)


def _write_note(date_str: str, content: str) -> None:
    os.makedirs(_DAILY_NOTES_DIR, exist_ok=True)
    with open(os.path.join(_DAILY_NOTES_DIR, f"{date_str}.md"), "w", encoding="utf-8") as f:
        f.write(content)


def test_search_daily_notes_returns_empty_when_dir_missing():
    assert search_daily_notes("식당") == []


def test_search_daily_notes_returns_empty_for_blank_keyword():
    _write_note("2026-09-10", "- 천미향에서 점심")

    assert search_daily_notes("") == []


def test_search_daily_notes_finds_matching_lines():
    _write_note("2026-09-10", "# 2026-09-10\n- **장소**: [[천미향]]\n- 아침은 그릭요거트")

    results = search_daily_notes("천미향")

    assert results == [{"date": "2026-09-10", "line": "- **장소**: [[천미향]]"}]


def test_search_daily_notes_returns_recent_dates_first():
    # 오래된 것부터 채우면 상한을 다 쓰고 정작 궁금한 최근 기록이 잘려나간다.
    for date_str in ("2026-09-01", "2026-09-05", "2026-09-10"):
        _write_note(date_str, "- 점심으로 탕볶밥")

    dates = [r["date"] for r in search_daily_notes("탕볶밥")]

    assert dates == ["2026-09-10", "2026-09-05", "2026-09-01"]


def test_search_daily_notes_caps_hits_per_note():
    _write_note("2026-09-10", "\n".join(["- 탕볶밥"] * 10))

    assert len(search_daily_notes("탕볶밥", max_per_note=2)) == 2


def test_search_daily_notes_ignores_non_date_filenames():
    os.makedirs(_DAILY_NOTES_DIR, exist_ok=True)
    with open(os.path.join(_DAILY_NOTES_DIR, "README.md"), "w", encoding="utf-8") as f:
        f.write("- 탕볶밥")

    assert search_daily_notes("탕볶밥") == []


# --- 폴백이 멀쩡한 일기를 덮어쓰지 못하게 --------------------------------------
# 2026-08-24 00:00에 정상 합성된 2026-08-23.md(1,999자)를, 같은 날 20:30 사용자가
# 8/23 일을 추가로 말해서 돌아간 소급 갱신이 429 3연속 실패 후 폴백 455자로 덮어썼다.
# 20일 넘게 그 상태로 남았고 위키도 그 축약본을 ingest했다.

_GOOD_NOTE = "---\ndate: 2026-08-23\n---\n\n# 2026-08-23 일과 기록\n\n## 🌅 오전\n- **09:30 기상**"
_FALLBACK = DailyNote("# 2026-08-23 일과 기록\n\n## 수집된 정보\n- 09:30 기상", is_fallback=True)


def test_fallback_never_overwrites_an_existing_note():
    save_daily_note("2026-08-23", _GOOD_NOTE)

    assert save_daily_note_if_not_downgrade("2026-08-23", _FALLBACK) is None
    assert read_daily_note("2026-08-23") == _GOOD_NOTE


def test_fallback_is_still_written_when_no_note_exists_yet():
    # 자정 job이 처음 만드는 경우엔 맨몸 fact 나열이라도 있는 게 낫다.
    assert read_daily_note("2026-08-23") is None

    path = save_daily_note_if_not_downgrade("2026-08-23", _FALLBACK)

    assert path is not None
    assert read_daily_note("2026-08-23") == _FALLBACK.markdown


def test_real_synthesis_always_overwrites():
    # 폴백이 아닌 정상 합성본은 기존 일기를 갱신해야 한다 — 소급 반영의 본래 목적이다.
    save_daily_note("2026-08-23", _GOOD_NOTE)
    updated = DailyNote(_GOOD_NOTE + "\n- **스탭퍼 50분**", is_fallback=False)

    assert save_daily_note_if_not_downgrade("2026-08-23", updated) is not None
    assert "스탭퍼 50분" in read_daily_note("2026-08-23")


def test_daily_note_path_rejects_malformed_date():
    with pytest.raises(ValueError):
        daily_note_path("../../etc/passwd")
