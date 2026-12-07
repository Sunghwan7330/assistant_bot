import os
import shutil
from datetime import date

import pytest

from app.config import WIKI_DIR
from app.wiki_reader import (
    DEFAULT_SCHEDULE_CONTEXT,
    DEFAULT_WIKI_PROFILE,
    NO_UPCOMING_OCCASIONS,
    get_schedule_context,
    get_upcoming_occasions,
    get_wiki_profile,
    read_wiki_page,
    search_wiki,
    search_wiki_content,
)


@pytest.fixture(autouse=True)
def _clean_wiki_dir():
    """conftest가 WIKI_DIR을 세션 전체에 걸쳐 임시 경로 하나로 고정해두므로,
    테스트끼리 서로 영향 안 주도록 매 테스트 전후로 비워준다."""
    if os.path.isdir(WIKI_DIR):
        shutil.rmtree(WIKI_DIR)
    yield
    if os.path.isdir(WIKI_DIR):
        shutil.rmtree(WIKI_DIR)


def _write(rel_path: str, content: str) -> None:
    full_path = os.path.join(WIKI_DIR, rel_path)
    os.makedirs(os.path.dirname(full_path), exist_ok=True)
    with open(full_path, "w", encoding="utf-8") as f:
        f.write(content)


def test_get_wiki_profile_returns_default_when_missing():
    assert get_wiki_profile() == DEFAULT_WIKI_PROFILE


def test_get_wiki_profile_reads_file_content():
    _write("나.md", "# 나\n- 평일 07:30 기상")

    assert get_wiki_profile() == "# 나\n- 평일 07:30 기상"


def test_search_wiki_returns_empty_when_dir_missing():
    assert search_wiki("정승구 잘 지내?") == []


def test_search_wiki_matches_filename_substring():
    _write("people/정승구.md", "- 2021-12 결혼")
    _write("people/한찬혁.md", "- 8년지기 친구")

    results = search_wiki("어제 정승구 만났어")

    assert len(results) == 1
    assert results[0]["title"] == "정승구"
    assert results[0]["content"] == "- 2021-12 결혼"


def test_search_wiki_returns_empty_when_no_name_mentioned():
    _write("people/정승구.md", "- 2021-12 결혼")

    assert search_wiki("오늘 점심 뭐 먹지") == []


def test_search_wiki_excludes_meta_pages():
    _write("_index.md", "카탈로그")
    _write("나.md", "프로필")
    _write("log.md", "로그")

    # "나"는 아주 흔한 대명사라 거의 모든 문장에 부분 문자열로 등장하지만,
    # 나.md/_index.md/log.md는 검색 대상에서 제외되어야 한다.
    assert search_wiki("나 오늘 좀 피곤하다") == []


def test_search_wiki_respects_max_pages():
    for name in ["가", "나다", "라마", "바사"]:
        _write(f"people/{name}.md", f"content-{name}")

    results = search_wiki("가나다라마바사", max_pages=2)

    assert len(results) == 2


def test_search_wiki_truncates_long_pages():
    _write("people/정승구.md", "x" * 2000)

    results = search_wiki("정승구", max_chars_per_page=100)

    assert len(results[0]["content"]) == 100


def test_get_schedule_context_returns_default_when_missing():
    assert get_schedule_context() == DEFAULT_SCHEDULE_CONTEXT


def test_get_schedule_context_reads_both_files():
    _write("schedule/기념일.md", "- 01-30 (양력): 생일")
    _write("schedule/일정.md", "- 2026-08-22 (토): 친구 모임")

    result = get_schedule_context()

    assert "### 기념일" in result
    assert "- 01-30 (양력): 생일" in result
    assert "### 일정" in result
    assert "- 2026-08-22 (토): 친구 모임" in result


def test_get_schedule_context_handles_only_one_file_present():
    _write("schedule/기념일.md", "- 01-30 (양력): 생일")

    result = get_schedule_context()

    assert "### 기념일" in result
    assert "### 일정" not in result


def test_get_schedule_context_picks_up_new_files_without_code_changes():
    # 파일명을 하드코딩하지 않고 glob으로 찾으므로, wiki-AGENTS.md 쪽에 세 번째
    # 파일(예: 휴가.md)이 새로 생겨도 코드 수정 없이 자동으로 포함돼야 한다.
    _write("schedule/휴가.md", "- 2026-09-01 ~ 09-03: 여름 휴가")

    result = get_schedule_context()

    assert "### 휴가" in result
    assert "여름 휴가" in result


def test_get_schedule_context_excludes_index_file():
    _write("schedule/_index.md", "카탈로그")
    _write("schedule/기념일.md", "- 01-30 (양력): 생일")

    result = get_schedule_context()

    assert "### _index" not in result
    assert "카탈로그" not in result


def test_read_wiki_page_returns_none_when_missing():
    assert read_wiki_page("people/없는사람.md") is None


def test_read_wiki_page_reads_existing_page():
    _write("people/정승구.md", "- 2021-12 결혼")

    assert read_wiki_page("people/정승구.md") == "- 2021-12 결혼"


def test_read_wiki_page_rejects_path_traversal():
    with pytest.raises(ValueError):
        read_wiki_page("../../etc/passwd")


def test_search_wiki_content_returns_empty_when_dir_missing():
    assert search_wiki_content("식당") == []


def test_search_wiki_content_returns_empty_for_blank_keyword():
    _write("places/천미향.md", "- 회사 근처 중식당")

    assert search_wiki_content("") == []
    assert search_wiki_content("   ") == []


def test_search_wiki_content_matches_inside_page_body():
    # 파일명 매칭(search_wiki)과 달리, 사용자가 이름을 몰라도("식당") 본문에서 찾아낸다.
    _write("places/천미향.md", "# 천미향\n- 회사 근처 중식당 (탕볶밥).\n- 9/10 탕볶밥으로 점심.")
    _write("people/박동석.md", "# 박동석\n- 회사 동료.")

    results = search_wiki_content("식당")

    assert len(results) == 1
    assert results[0]["path"] == os.path.join("places", "천미향.md")
    assert "중식당" in results[0]["line"]


def test_search_wiki_content_includes_index_pages():
    # 파일명 매칭용 _EXCLUDED_FILENAMES와 정반대 — 내용 검색에선 _index.md가 제일 값지다.
    _write("places/_index.md", "- [[천미향]] — 회사 근처 중식당. 8/26, 9/10 두 차례 점심")
    _write("index.md", "- [[places/_index|장소]] (9) — 본가, 회사, 천미향")

    paths = {r["path"] for r in search_wiki_content("천미향")}

    assert os.path.join("places", "_index.md") in paths
    assert "index.md" in paths


def test_search_wiki_content_excludes_log_and_profile():
    # log.md는 ingest 연대기라 노이즈, 나.md는 이미 프롬프트에 통째로 들어가 있어 중복.
    _write("log.md", "## [2026-09-10] ingest | 천미향에서 탕볶밥 점심")
    _write("나.md", "- 점심은 주로 천미향 같은 회사 근처 식당에서 해결")
    _write("places/천미향.md", "- 회사 근처 중식당")

    results = search_wiki_content("천미향")

    assert [r["path"] for r in results] == [os.path.join("places", "천미향.md")]


def test_search_wiki_content_is_case_insensitive():
    _write("work/AI 비서 토이프로젝트.md", "- Claude Code로 개발 중")

    assert len(search_wiki_content("claude code")) == 1


def test_search_wiki_content_trims_very_long_line_around_match():
    # index.md의 "현황"은 줄바꿈 없이 5천 자를 넘는 한 줄이라, 통째로 돌려주면
    # 매칭 하나가 프롬프트를 잡아먹는다.
    long_line = "앞" * 3000 + "천미향에서 탕볶밥" + "뒤" * 3000
    _write("index.md", long_line)

    results = search_wiki_content("천미향", context_chars=50)

    assert len(results) == 1
    line = results[0]["line"]
    assert "천미향에서 탕볶밥" in line
    assert len(line) < 200          # 6천 자짜리 줄이 잘려 나왔다
    assert line.startswith("…") and line.endswith("…")


def test_search_wiki_content_caps_hits_per_page():
    _write("places/천미향.md", "\n".join(f"- {i}회 방문: 탕볶밥" for i in range(10)))

    assert len(search_wiki_content("탕볶밥", max_per_page=3)) == 3


def test_search_wiki_content_caps_total_results():
    for name in ("가", "나", "다", "라"):
        _write(f"places/{name}.md", "- 점심\n- 점심\n- 점심")

    assert len(search_wiki_content("점심", max_results=5)) == 5


def test_search_wiki_content_matches_page_title_even_if_body_never_repeats_it():
    # 실제 볼트는 모든 페이지가 "# 제목"으로 시작하지만 그건 위키 쪽 컨벤션이라
    # 기대면 안 된다 — 본문에 이름이 한 번도 안 나와도 제목으로 찾아져야 한다.
    _write("places/천미향.md", "---\ntype: place\n---\n\n- 회사 근처 중식당 (탕볶밥).")

    results = search_wiki_content("천미향")

    assert len(results) == 1
    assert results[0]["path"] == os.path.join("places", "천미향.md")
    assert "제목 일치" in results[0]["line"]
    assert "회사 근처 중식당" in results[0]["line"]  # 이 페이지가 뭔지 한 줄로 같이 보여준다


def test_search_wiki_content_returns_latest_occurrences_of_a_very_long_line():
    # index.md "현황"처럼 시간순으로 덧붙여 쓴 초장문 한 줄에서, 앞에서 한 건만 뽑으면
    # 제일 오래된 언급만 걸리고 최신 상황이 묻힌다 (실제로 `드라마` 검색이 9/7
    # "시청 중"만 돌려주고 9/9 완결을 놓쳤다).
    long_line = (
        "9/7 드라마 6화 시청" + "중간" * 500
        + "9/8 드라마 8화 시청" + "중간" * 500
        + "9/9 드라마 완결 시청"
    )
    _write("index.md", long_line)

    results = search_wiki_content("드라마", context_chars=30, max_per_page=2)
    joined = " ".join(r["line"] for r in results)

    assert len(results) == 2
    assert "9/9 드라마 완결 시청" in joined   # 최신 언급이 반드시 포함된다
    assert "9/7" not in joined                # 상한을 넘으면 오래된 쪽이 밀려난다


def test_search_wiki_content_merges_overlapping_windows():
    # 가까이 붙은 매칭 두 개가 각각 창을 만들면 같은 텍스트를 두 번 보내게 된다.
    long_line = "앞" * 500 + "운동 그리고 운동" + "뒤" * 500
    _write("index.md", long_line)

    results = search_wiki_content("운동", context_chars=50, max_per_page=3)

    assert len(results) == 1
    assert "운동 그리고 운동" in results[0]["line"]


# ---------------------------------------------------------------------------
# 다가오는 기념일·일정 계산 (get_upcoming_occasions)
# ---------------------------------------------------------------------------

def test_upcoming_occasions_returns_default_when_no_schedule_dir():
    assert get_upcoming_occasions(date(2026, 9, 14)) == NO_UPCOMING_OCCASIONS


def test_upcoming_occasions_computes_days_left_and_weekday():
    _write("schedule/일정.md", "- 2026-09-15 (화): Claude 플랜 취소하기")

    result = get_upcoming_occasions(date(2026, 9, 14))

    assert "내일" in result
    assert "2026-09-15 화" in result
    assert "Claude 플랜 취소하기" in result


def test_upcoming_occasions_labels_today_and_dday():
    _write("schedule/일정.md", "- 2026-09-14 (월): 오늘 일정\n- 2026-09-18 (금): 나흘 뒤 일정")

    result = get_upcoming_occasions(date(2026, 9, 14))

    assert "오늘 (2026-09-14" in result
    assert "D-4 (2026-09-18" in result


def test_upcoming_occasions_converts_lunar_birthday_correctly():
    # 실제 사고 회귀: 2026-08-26에 봇이 음력 7/19를 양력 8/30이라 두 번 답했고
    # (정답 8/31), 그 틀린 날짜로 8/27 체크인에서 먼저 언급까지 했다.
    _write("schedule/기념일.md", "- 07-19 (음력): [[박부영]](어머니) 생일")

    result = get_upcoming_occasions(date(2026, 8, 26))

    assert "2026-08-31" in result
    assert "2026-08-30" not in result
    assert "음력" in result  # 환산된 값임을 프롬프트에서 알 수 있어야 한다


def test_upcoming_occasions_finds_lunar_date_that_falls_in_next_solar_year():
    # 음력 12-12는 양력으로 이듬해 1월이다. 올해 연도만 넣어보면 눈앞의 날짜를 놓친다.
    _write("schedule/기념일.md", "- 12-12 (음력): [[조용선]](아버지) 생일")

    result = get_upcoming_occasions(date(2027, 1, 14))

    assert "2027-01-19" in result


def test_upcoming_occasions_rolls_recurring_date_to_next_year():
    _write("schedule/기념일.md", "- 01-22 (양력): [[최서영]] 생일")

    # 올해 1/22은 이미 지났으므로 내년 1/22이 잡혀야 하고, 지평선 밖이라 안 나온다.
    assert get_upcoming_occasions(date(2026, 9, 14)) == NO_UPCOMING_OCCASIONS
    # 내년 1/22 직전이면 잡힌다.
    assert "2027-01-22" in get_upcoming_occasions(date(2027, 1, 20))


def test_upcoming_occasions_respects_horizon():
    _write("schedule/일정.md", "- 2026-11-22 (일): [[김형주]] 결혼식")

    assert get_upcoming_occasions(date(2026, 9, 14)) == NO_UPCOMING_OCCASIONS
    assert "결혼식" in get_upcoming_occasions(date(2026, 11, 18))


def test_upcoming_occasions_excludes_past_dates():
    _write("schedule/일정.md", "- 2026-09-10 (목): 지나간 일정")

    assert get_upcoming_occasions(date(2026, 9, 14)) == NO_UPCOMING_OCCASIONS


def test_upcoming_occasions_parses_line_without_calendar_marker():
    # 실제 파일에는 "- **11-23: ...**"처럼 (양력) 표기가 빠지고 강조가 붙은 줄도 있다.
    _write("schedule/기념일.md", "- **11-23: [[최서영]]과의 교제 기념일** (2014-11-23 시작)")

    result = get_upcoming_occasions(date(2026, 11, 20))

    assert "2026-11-23" in result
    assert "**" not in result  # 강조 기호는 털어낸다


def test_upcoming_occasions_dedupes_cross_listed_entry():
    # 위키가 같은 날짜를 기념일.md와 일정.md 양쪽에 일부러 교차 등재한다.
    _write("schedule/기념일.md", "- 11-23 (양력): [[최서영]]과의 교제 기념일")
    _write("schedule/일정.md", "- 2026-11-23 (월): [[최서영]]과 12주년 (기념일에도 등재)")

    result = get_upcoming_occasions(date(2026, 11, 20))

    assert len(result.splitlines()) == 1


def test_upcoming_occasions_keeps_distinct_same_day_entries_without_wikilinks():
    # 기일 항목에는 위키링크가 없는 줄이 많다 (큰이모, 외할머니, 작은아빠 등).
    # 링크 없음을 하나의 키로 뭉치면 같은 날짜의 다른 항목이 조용히 사라진다.
    _write("schedule/기념일.md", "- 12-14: 외할머니 기일\n- 12-14: 작은할아버지 기일")

    result = get_upcoming_occasions(date(2026, 12, 12))

    assert len(result.splitlines()) == 2
    assert "외할머니 기일" in result
    assert "작은할아버지 기일" in result


def test_upcoming_occasions_ignores_unparseable_lines():
    # 형식은 위키 쪽 소유라, 해석 못 하는 줄이 섞여도 죽지 않고 건너뛰어야 한다.
    _write(
        "schedule/기념일.md",
        "---\ntype: schedule-recurring\n---\n\n"
        "# 기념일\n\n> 형식: `- MM-DD (양력/음력): 무엇`\n\n"
        "## 생일\n- 09-16 (양력): [[김승수]] 생일\n"
        "- 날짜 없는 이상한 줄\n",
    )

    result = get_upcoming_occasions(date(2026, 9, 14))

    assert result.splitlines() == [f"- D-2 (2026-09-16 수, 이번 주 수요일): [[김승수]] 생일"]


def test_upcoming_occasions_splits_multiple_entries_on_one_line():
    # 실제 기념일.md 회귀: 대학원방 선배 셋의 생일이 가운뎃점으로 한 줄에 이어져 있다.
    # 나누지 않으면 뒤 두 명의 생일은 영영 잡히지 않았다 (2026-10-19 당일에도 "없음").
    _write(
        "schedule/기념일.md",
        "- 11-10 (양력): [[김성훈]] 생일 · 10-19 (양력): [[정수민]] 생일 "
        "· 08-08 (양력): [[허환]] 생일 — [[대학원방]] 선배들",
    )

    assert "[[정수민]] 생일" in get_upcoming_occasions(date(2026, 10, 17))
    assert "[[허환]] 생일" in get_upcoming_occasions(date(2026, 8, 5))

    # 그리고 앞 항목의 설명에 뒤 항목의 날짜가 남아 있으면 안 된다 — 계산된 D-n 옆에
    # 계산 안 된 날짜를 같이 넘기는 게 이 함수가 없애려던 바로 그 문제다.
    first = get_upcoming_occasions(date(2026, 11, 8))
    assert first == "- D-2 (2026-11-10 화, 다음 주 화요일): [[김성훈]] 생일"


def test_upcoming_occasions_ignores_dates_inside_description():
    # 설명 본문에는 날짜가 흔히 섞인다. 구분자 없이 붙은 숫자를 새 항목으로 오인하면
    # 있지도 않은 기념일이 생긴다.
    _write(
        "schedule/기념일.md",
        "- 04-12: 작은아빠 기일 — 2021-04-12 별세, 49재는 5/28 청주 (2026-09-13 확인)",
    )

    assert get_upcoming_occasions(date(2026, 9, 14)) == NO_UPCOMING_OCCASIONS
    assert len(get_upcoming_occasions(date(2027, 4, 10)).splitlines()) == 1


def test_upcoming_occasions_does_not_read_oneoff_line_as_recurring():
    # `- 2026-11-22: ...`의 뒷부분("11-22: ...")이 반복 기념일로도 잡히면
    # 같은 일정이 매년 반복되는 것으로 중복 등록된다.
    _write("schedule/일정.md", "- 2026-11-22: [[김형주]] 결혼식")

    result = get_upcoming_occasions(date(2026, 11, 20))

    assert result.splitlines() == ["- D-2 (2026-11-22 일, 이번 주 일요일): [[김형주]] 결혼식"]


def test_upcoming_occasions_truncates_long_description():
    _write("schedule/일정.md", "- 2026-09-16 (수): " + "아주 긴 설명 " * 30)

    line = get_upcoming_occasions(date(2026, 9, 14)).splitlines()[0]

    assert len(line) < 140
    assert line.endswith("…")


def test_upcoming_occasions_does_not_truncate_inside_a_wikilink():
    # 90자 경계가 [[이름]] 한가운데 떨어지면 "[[박부"처럼 열린 링크가 남는다.
    # 반쪽 이름은 없는 사람 이름처럼 읽히므로 통째로 잘려야 한다.
    _write("schedule/일정.md", "- 2026-09-16 (수): " + "긴 설명 " * 21 + "[[박부영]]과 저녁")

    line = get_upcoming_occasions(date(2026, 9, 14)).splitlines()[0]

    assert line.count("[[") == line.count("]]")
    assert "[[박부" not in line
    assert line.endswith("…")


def test_upcoming_occasions_labels_next_week_explicitly():
    # 실제 사고 회귀: 2026-12-07(월) 체크인이 D-7인 12/14(월) 기일을 "이번 주 월요일"이라 했다.
    _write("schedule/기념일.md", "- 12-14: 외할머니 기일")

    result = get_upcoming_occasions(date(2026, 12, 7))

    assert "다음 주 월요일" in result
    assert "이번 주" not in result


def test_upcoming_occasions_labels_this_week():
    _write("schedule/일정.md", "- 2026-12-11 (금): 팀 회식")

    result = get_upcoming_occasions(date(2026, 12, 7))

    assert "이번 주 금요일" in result


def test_upcoming_occasions_shows_ongoing_range_with_last_day():
    # 실제 사고 회귀: 휴가가 12/4까지인데 12/3 체크인이 "연차 마지막 날"이라 했다.
    _write("schedule/일정.md", "- 2026-11-30 (월) ~ 2026-12-04 (금): 연차 휴가")

    result = get_upcoming_occasions(date(2026, 12, 3))

    assert "진행 중" in result
    assert "5일 중 4일째" in result
    assert "내일(2026-12-04 금)이 마지막 날" in result
    assert "연차 휴가" in result


def test_upcoming_occasions_range_last_day_and_after():
    _write("schedule/일정.md", "- 2026-11-30 (월) ~ 12-04 (금): 연차 휴가")

    assert "오늘이 마지막 날" in get_upcoming_occasions(date(2026, 12, 4))
    assert get_upcoming_occasions(date(2026, 12, 5)) == NO_UPCOMING_OCCASIONS


def test_upcoming_occasions_future_range_shows_end():
    _write("schedule/일정.md", "- 2026-12-24 (목) ~ 2026-12-27 (일): 제주 여행")

    result = get_upcoming_occasions(date(2026, 12, 21))

    assert "D-3 (2026-12-24 목, 이번 주 목요일 ~ 2026-12-27 일까지)" in result
