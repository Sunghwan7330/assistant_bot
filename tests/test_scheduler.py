"""
target_chat_id 기본값 로직 회귀 테스트. 재기동 직후 target_chat_id가 None으로
남아있어서 능동형 알림/자정 일기 전송이 스킵되던 실제 프로덕션 버그
(scheduler.py의 _default_target_chat_id 도입 배경)를 다시 잡아내기 위함.
"""
import sqlite3
from types import SimpleNamespace
from unittest.mock import AsyncMock

from freezegun import freeze_time
from telegram.error import NetworkError

from app import scheduler
from app import telegram_utils
from app.database import save_today_fact
from app.obsidian_writer import DailyNote, read_daily_note, save_daily_note


def test_default_target_chat_id_parses_valid_numeric_id(monkeypatch):
    monkeypatch.setattr(scheduler, "ALLOWED_TELEGRAM_USER_ID", "681097799")
    assert scheduler._default_target_chat_id() == 681097799


def test_default_target_chat_id_returns_none_when_unset(monkeypatch):
    monkeypatch.setattr(scheduler, "ALLOWED_TELEGRAM_USER_ID", "")
    assert scheduler._default_target_chat_id() is None


def test_default_target_chat_id_returns_none_for_non_numeric_value(monkeypatch):
    monkeypatch.setattr(scheduler, "ALLOWED_TELEGRAM_USER_ID", "not-a-number")
    assert scheduler._default_target_chat_id() is None


def test_module_level_target_chat_id_set_at_import_time():
    # conftest.py가 import 전에 ALLOWED_TELEGRAM_USER_ID="12345"를 세팅해두므로,
    # 재시작 직후(=이 모듈이 막 import된 시점)에도 target_chat_id가 이미
    # 채워져 있어야 한다 — 이게 바로 그 버그가 고쳐졌는지 보는 핵심 단언.
    assert scheduler.target_chat_id == 12345


def test_set_and_get_target_chat_id_roundtrip():
    original = scheduler.get_target_chat_id()
    try:
        scheduler.set_target_chat_id(999)
        assert scheduler.get_target_chat_id() == 999
    finally:
        scheduler.set_target_chat_id(original)


async def test_midnight_job_sends_full_note_without_truncating_or_markdown(monkeypatch):
    # 예전엔 4000자 넘으면 [:3900]+"..."로 뒷부분을 잘라 버렸다 — send_long_message로
    # 바꾼 뒤에는 내용 손실 없이 나눠 보내되, 자정 일기는 의도적으로 계속 평문
    # (parse_mode=None)이어야 한다.
    save_today_fact("2026-08-18", "테스트 사실")  # today_facts/chat_logs 둘 다 비어있으면 스킵되므로

    long_note = "가" * 5000

    async def fake_generate(date_str, today_facts, chat_logs):
        return DailyNote(long_note, is_fallback=False)

    monkeypatch.setattr(scheduler, "generate_daily_note_markdown", fake_generate)
    monkeypatch.setattr(scheduler, "save_daily_note_if_not_downgrade",
                        lambda date_str, note: f"/fake/{date_str}.md")

    fake_bot = AsyncMock()
    monkeypatch.setattr(scheduler, "telegram_app", SimpleNamespace(bot=fake_bot))
    monkeypatch.setattr(scheduler, "target_chat_id", 999)

    with freeze_time("2026-08-19 00:00:05"):
        await scheduler.run_midnight_daily_note_job()

    all_sent = "".join(call.kwargs["text"] for call in fake_bot.send_message.call_args_list)
    assert long_note in all_sent  # 어디에도 잘리지 않고 전부 전달됨
    assert all(call.kwargs.get("parse_mode") is None for call in fake_bot.send_message.call_args_list)


async def test_wiki_health_job_sends_alert_and_keeps_it_out_of_raw(monkeypatch):
    # raw/는 위키 compile의 입력이라, "위키 compile이 실패했다"는 알림을 거기 남기면
    # 다음 compile이 그걸 그날의 일과로 읽어 위키에 적어 넣는다. chat_logs에는 남겨야
    # 사용자가 되물었을 때 봇이 자기가 한 말을 안다.
    saved_raw, saved_chat = [], []
    monkeypatch.setattr(scheduler, "check_wiki_health", lambda: "⚠️ LLM Wiki 갱신에 문제가 있어 보입니다.\n\n• 오늘 compile 기록이 오류로 끝났습니다.")
    monkeypatch.setattr(scheduler, "save_raw_chat_log", lambda *a: saved_raw.append(a))
    monkeypatch.setattr(scheduler, "save_chat_message", lambda *a: saved_chat.append(a))

    fake_bot = AsyncMock()
    monkeypatch.setattr(scheduler, "telegram_app", SimpleNamespace(bot=fake_bot))
    monkeypatch.setattr(scheduler, "target_chat_id", 999)

    await scheduler.run_wiki_health_check_job()

    sent = fake_bot.send_message.call_args.kwargs
    assert "LLM Wiki 갱신에 문제" in sent["text"]
    assert sent["parse_mode"] is None  # compile 로그의 원문 에러가 섞이므로 평문
    assert saved_chat and saved_chat[0][0] == "bot"
    assert saved_raw == []


async def test_wiki_health_job_stays_silent_when_healthy(monkeypatch):
    monkeypatch.setattr(scheduler, "check_wiki_health", lambda: None)

    fake_bot = AsyncMock()
    monkeypatch.setattr(scheduler, "telegram_app", SimpleNamespace(bot=fake_bot))
    monkeypatch.setattr(scheduler, "target_chat_id", 999)

    await scheduler.run_wiki_health_check_job()

    fake_bot.send_message.assert_not_called()


async def test_wiki_health_job_skips_when_no_target_chat(monkeypatch):
    monkeypatch.setattr(scheduler, "target_chat_id", None)
    called = []
    monkeypatch.setattr(scheduler, "check_wiki_health", lambda: called.append(1))

    await scheduler.run_wiki_health_check_job()

    assert called == []


# --- 재시작으로 건너뛴 위키 점검 보정 -----------------------------------------
# 2026-09-15 회귀: 볼트 compile이 429로 통째로 실패한 날, 봇이 09:13에 시작하는 바람에
# 09:05 점검이 아예 실행되지 않아 아무도 알림을 못 받았다. APScheduler cron은 프로세스가
# 죽어 있던 동안의 실행을 메워주지 않는다.

def _catchup_jobs():
    return [j for j in scheduler.scheduler.get_jobs() if j.name == "wiki_health_catchup"]


def test_wiki_health_catchup_scheduled_when_restarted_after_check_time(monkeypatch):
    monkeypatch.setattr(scheduler, "get_job_last_run_date", lambda name: None)
    added = []
    monkeypatch.setattr(scheduler.scheduler, "add_job", lambda *a, **k: added.append(k))

    with freeze_time("2026-09-15 09:13:02"):  # 09:05를 지나 시작
        scheduler._schedule_wiki_health_catchup()

    assert [k.get("name") for k in added] == ["wiki_health_catchup"]
    # 보정 job은 스케줄링 시점(오늘)의 날짜를 target_date로 못 박아 넘겨야 한다 —
    # 안 그러면 실행이 자정을 넘길 때 mark_job_run이 엉뚱한 날짜를 기록한다
    # (test_wiki_health_job_records_scheduled_date_not_execution_time_across_midnight 참고).
    assert added[0]["kwargs"] == {"target_date": "2026-09-15"}


def test_wiki_health_catchup_skipped_when_already_ran_today(monkeypatch):
    monkeypatch.setattr(scheduler, "get_job_last_run_date", lambda name: "2026-09-15")
    added = []
    monkeypatch.setattr(scheduler.scheduler, "add_job", lambda *a, **k: added.append(k.get("name")))

    # 하루에 여러 번 재시작해도 같은 점검이 반복되면 안 된다.
    with freeze_time("2026-09-15 14:30:00"):
        scheduler._schedule_wiki_health_catchup()

    assert added == []


def test_wiki_health_catchup_skipped_before_check_time(monkeypatch):
    monkeypatch.setattr(scheduler, "get_job_last_run_date", lambda name: None)
    added = []
    monkeypatch.setattr(scheduler.scheduler, "add_job", lambda *a, **k: added.append(k.get("name")))

    # 아직 09:05 전이면 정규 cron이 알아서 돈다.
    with freeze_time("2026-09-15 07:00:00"):
        scheduler._schedule_wiki_health_catchup()

    assert added == []


def test_wiki_health_catchup_survives_db_failure(monkeypatch):
    # 이 함수는 post_init(init_scheduler) 경로에서 동기적으로 불린다 — PTB의 __run()은
    # post_init 주변에 KeyboardInterrupt/SystemExit 말고는 아무 except도 두지 않으므로,
    # get_job_last_run_date()가 예외를 내면(sqlite "database is locked" 등) 봇이 폴링을
    # 시작하기도 전에 통째로 죽는다. 이번 재시작의 보정만 건너뛰고 살아남아야 한다.
    def _boom(name):
        raise sqlite3.OperationalError("database is locked")
    monkeypatch.setattr(scheduler, "get_job_last_run_date", _boom)
    added = []
    monkeypatch.setattr(scheduler.scheduler, "add_job", lambda *a, **k: added.append(k.get("name")))

    with freeze_time("2026-09-15 09:13:02"):  # 09:05를 지나 시작
        scheduler._schedule_wiki_health_catchup()  # 예외 없이 반환해야 한다

    assert added == []  # 조회를 못 했으니 이번엔 보정도 걸지 않는다


async def test_wiki_health_job_records_run_date(monkeypatch):
    # 보정이 "오늘 이미 돌았다"를 알려면 점검이 끝날 때 날짜를 남겨야 한다.
    monkeypatch.setattr(scheduler, "check_wiki_health", lambda: None)
    monkeypatch.setattr(scheduler, "telegram_app", SimpleNamespace(bot=AsyncMock()))
    monkeypatch.setattr(scheduler, "target_chat_id", 999)
    marked = []
    monkeypatch.setattr(scheduler, "mark_job_run", lambda name, date: marked.append((name, date)))

    with freeze_time("2026-09-15 09:05:00"):
        await scheduler.run_wiki_health_check_job()

    assert marked == [(scheduler.WIKI_HEALTH_JOB, "2026-09-15")]


async def test_wiki_health_job_records_scheduled_date_not_execution_time_across_midnight(monkeypatch):
    # 23:59:45에 재시작 -> 30초 뒤 보정이 다음날 00:00:15에 실행되는 경우. target_date
    # 없이 datetime.now()로 기록하면 원래 보정하려던 날짜는 "안 돈 것"으로 영영 남고,
    # 대신 다음날 날짜가 "이미 돌았다"로 잘못 찍혀 그날의 진짜 09:05 점검이 재시작과
    # 겹치면 스킵될 수 있다 — target_date를 넘기면 실행 시각과 무관하게 의도한
    # 날짜가 기록돼야 한다.
    monkeypatch.setattr(scheduler, "check_wiki_health", lambda: None)
    monkeypatch.setattr(scheduler, "telegram_app", SimpleNamespace(bot=AsyncMock()))
    monkeypatch.setattr(scheduler, "target_chat_id", 999)
    marked = []
    monkeypatch.setattr(scheduler, "mark_job_run", lambda name, date: marked.append((name, date)))

    with freeze_time("2026-09-16 00:00:15"):  # 실제 실행 시각은 이미 다음날
        await scheduler.run_wiki_health_check_job(target_date="2026-09-15")  # 보정 대상 날짜

    assert marked == [(scheduler.WIKI_HEALTH_JOB, "2026-09-15")]


async def test_wiki_health_job_does_not_record_when_send_fails(monkeypatch):
    # 전송이 실패하면 오늘 점검은 안 돈 것으로 남아야 다음 재시작 때 보정 대상이 된다.
    monkeypatch.setattr(scheduler, "check_wiki_health", lambda: "⚠️ 문제\n\n• 줄\n• 줄")
    monkeypatch.setattr(scheduler, "telegram_app", SimpleNamespace(bot=AsyncMock()))
    monkeypatch.setattr(scheduler, "target_chat_id", 999)
    monkeypatch.setattr(scheduler, "_send_to_user", AsyncMock(side_effect=NetworkError("끊김")))
    monkeypatch.setattr(scheduler, "notify_error", AsyncMock())
    marked = []
    monkeypatch.setattr(scheduler, "mark_job_run", lambda name, date: marked.append(name))

    await scheduler.run_wiki_health_check_job()

    assert marked == []


async def test_wiki_health_job_marks_run_even_if_chat_log_save_fails(monkeypatch):
    # 순서는 "전송 -> 완료 표시 -> 나머지 기록"이어야 한다. 전송이 성공한 뒤
    # save_chat_message가 실패해도 사용자는 이미 알림을 받았으니 오늘 점검은
    # "돈 것"으로 남아야 한다 — 순서가 반대였다면 재시작 때 job_runs가 여전히
    # 어제 날짜라 다음 보정이 똑같은 알림을 또 보냈을 것이다.
    def _boom(*a):
        raise sqlite3.OperationalError("database is locked")

    monkeypatch.setattr(scheduler, "check_wiki_health", lambda: "⚠️ 문제\n\n• 줄\n• 줄")
    monkeypatch.setattr(scheduler, "telegram_app", SimpleNamespace(bot=AsyncMock()))
    monkeypatch.setattr(scheduler, "target_chat_id", 999)
    monkeypatch.setattr(scheduler, "save_chat_message", _boom)
    monkeypatch.setattr(scheduler, "notify_error", AsyncMock())
    marked = []
    monkeypatch.setattr(scheduler, "mark_job_run", lambda name, date: marked.append((name, date)))

    with freeze_time("2026-09-15 09:05:00"):
        await scheduler.run_wiki_health_check_job()  # save_chat_message 실패를 삼키고 끝나야 한다

    assert marked == [(scheduler.WIKI_HEALTH_JOB, "2026-09-15")]


# --- "전송 성공한 것만 기록한다" 회귀 테스트 ----------------------------------
# 예전 순서(기록 -> 전송)에서는 전송이 실패해도 raw/에 이미 적힌 뒤였고, raw/는 위키
# compile의 입력이라 사용자가 본 적 없는 봇 발언이 그날의 일과로 위키에 들어갔다.


async def test_proactive_checkin_does_not_record_when_send_fails(monkeypatch):
    saved_raw, saved_chat = [], []
    monkeypatch.setattr(scheduler, "save_raw_chat_log", lambda *a: saved_raw.append(a))
    monkeypatch.setattr(scheduler, "save_chat_message", lambda *a: saved_chat.append(a))

    async def fake_eval(topic, facts, logs):
        return {"should_send": True, "message_to_send": "점심 뭐 드셨어요?"}

    monkeypatch.setattr(scheduler, "evaluate_proactive_checkin", fake_eval)

    async def boom(text, parse_mode=None):
        raise NetworkError("텔레그램 연결 끊김")

    monkeypatch.setattr(scheduler, "_send_to_user", boom)
    monkeypatch.setattr(scheduler, "telegram_app", SimpleNamespace(bot=AsyncMock()))
    monkeypatch.setattr(scheduler, "target_chat_id", 999)
    monkeypatch.setattr(scheduler, "notify_error", AsyncMock())

    await scheduler.run_proactive_checkin_job("점심 식사 메뉴 확인")

    assert saved_raw == []   # raw/ = 위키 compile 입력. 안 보낸 말이 절대 들어가면 안 된다
    assert saved_chat == []


async def test_proactive_checkin_records_after_successful_send(monkeypatch):
    saved_raw, saved_chat = [], []
    monkeypatch.setattr(scheduler, "save_raw_chat_log", lambda *a: saved_raw.append(a))
    monkeypatch.setattr(scheduler, "save_chat_message", lambda *a: saved_chat.append(a))

    async def fake_eval(topic, facts, logs):
        return {"should_send": True, "message_to_send": "점심 뭐 드셨어요?"}

    monkeypatch.setattr(scheduler, "evaluate_proactive_checkin", fake_eval)

    fake_bot = AsyncMock()
    monkeypatch.setattr(scheduler, "telegram_app", SimpleNamespace(bot=fake_bot))
    monkeypatch.setattr(scheduler, "target_chat_id", 999)

    await scheduler.run_proactive_checkin_job("점심 식사 메뉴 확인")

    assert fake_bot.send_message.call_args.kwargs["text"] == "점심 뭐 드셨어요?"
    assert saved_chat and saved_chat[0] == ("bot", "점심 뭐 드셨어요?")
    assert saved_raw and saved_raw[0][2] == "점심 뭐 드셨어요?"


async def test_proactive_checkin_send_goes_through_network_retry(monkeypatch):
    # 체크인은 예전에 bot.send_message를 직접 불러서 send_long_message의 네트워크
    # 재시도를 전혀 못 받았다 — 이제 한 번 끊겨도 재시도해서 결국 전달되어야 한다.
    monkeypatch.setattr(scheduler, "save_raw_chat_log", lambda *a: None)
    monkeypatch.setattr(scheduler, "save_chat_message", lambda *a: None)
    monkeypatch.setattr(telegram_utils.asyncio, "sleep", AsyncMock())

    async def fake_eval(topic, facts, logs):
        return {"should_send": True, "message_to_send": "안녕하세요"}

    monkeypatch.setattr(scheduler, "evaluate_proactive_checkin", fake_eval)

    fake_bot = AsyncMock(send_message=AsyncMock(side_effect=[NetworkError("끊김"), None]))
    monkeypatch.setattr(scheduler, "telegram_app", SimpleNamespace(bot=fake_bot))
    monkeypatch.setattr(scheduler, "target_chat_id", 999)

    await scheduler.run_proactive_checkin_job("아침")

    assert fake_bot.send_message.call_count == 2


async def test_reminder_send_failure_leaves_it_unsent_and_unrecorded(monkeypatch):
    # 실패한 알림은 is_sent=0으로 남아 다음 분에 다시 시도되어야 하고, 그 사이
    # raw/에는 아무것도 쌓이면 안 된다 (예전엔 1분마다 같은 줄이 중복 누적됐다).
    saved_raw, saved_chat, marked = [], [], []
    monkeypatch.setattr(scheduler, "get_due_reminders", lambda now: [{"id": 7, "content": "주간업무 작성"}])
    monkeypatch.setattr(scheduler, "mark_reminder_sent", lambda rid: marked.append(rid))
    monkeypatch.setattr(scheduler, "save_raw_chat_log", lambda *a: saved_raw.append(a))
    monkeypatch.setattr(scheduler, "save_chat_message", lambda *a: saved_chat.append(a))

    async def boom(text, parse_mode=None):
        raise NetworkError("텔레그램 연결 끊김")

    monkeypatch.setattr(scheduler, "_send_to_user", boom)
    monkeypatch.setattr(scheduler, "telegram_app", SimpleNamespace(bot=AsyncMock()))
    monkeypatch.setattr(scheduler, "target_chat_id", 999)

    await scheduler.check_pending_reminders_job()

    assert marked == []
    assert saved_raw == []
    assert saved_chat == []


async def test_reminder_failure_does_not_block_the_other_due_reminders(monkeypatch):
    # for문 전체를 try 하나로 감쌌던 탓에 첫 알림에서 튄 예외가 같은 시각의
    # 나머지 알림까지 통째로 건너뛰었다.
    marked = []
    monkeypatch.setattr(scheduler, "get_due_reminders", lambda now: [
        {"id": 1, "content": "실패할 알림"},
        {"id": 2, "content": "성공할 알림"},
    ])
    monkeypatch.setattr(scheduler, "mark_reminder_sent", lambda rid: marked.append(rid))
    monkeypatch.setattr(scheduler, "save_raw_chat_log", lambda *a: None)
    monkeypatch.setattr(scheduler, "save_chat_message", lambda *a: None)

    async def flaky(text, parse_mode=None):
        if "실패할" in text:
            raise NetworkError("끊김")

    monkeypatch.setattr(scheduler, "_send_to_user", flaky)
    monkeypatch.setattr(scheduler, "telegram_app", SimpleNamespace(bot=AsyncMock()))
    monkeypatch.setattr(scheduler, "target_chat_id", 999)

    await scheduler.check_pending_reminders_job()

    assert marked == [2]


async def test_reminder_marks_sent_then_records_and_uses_plain_text(monkeypatch):
    saved_raw, saved_chat, marked = [], [], []
    monkeypatch.setattr(scheduler, "get_due_reminders", lambda now: [{"id": 5, "content": "주간업무 작성"}])
    monkeypatch.setattr(scheduler, "mark_reminder_sent", lambda rid: marked.append(rid))
    monkeypatch.setattr(scheduler, "save_raw_chat_log", lambda *a: saved_raw.append(a))
    monkeypatch.setattr(scheduler, "save_chat_message", lambda *a: saved_chat.append(a))

    fake_bot = AsyncMock()
    monkeypatch.setattr(scheduler, "telegram_app", SimpleNamespace(bot=fake_bot))
    monkeypatch.setattr(scheduler, "target_chat_id", 999)

    await scheduler.check_pending_reminders_job()

    sent = fake_bot.send_message.call_args.kwargs
    assert sent["text"] == "⏰ [알림] 주간업무 작성"  # 별표가 그대로 보이던 문구 제거
    assert sent["parse_mode"] is None
    assert marked == [5]
    assert saved_chat and saved_raw


async def test_midnight_job_failure_tells_user_how_to_recover(monkeypatch):
    # 이 봇의 본 산출물이다. 실패하면 사용자는 아침에 일기가 안 온 것만 보고 이유를
    # 알 수 없으므로, notify_error(기본값 꺼짐)와 별개로 안내가 나가야 한다.
    save_today_fact("2026-08-18", "테스트 사실")

    async def boom(date_str, today_facts, chat_logs):
        raise RuntimeError("provider 폭발")

    monkeypatch.setattr(scheduler, "generate_daily_note_markdown", boom)
    monkeypatch.setattr(scheduler, "notify_error", AsyncMock())

    fake_bot = AsyncMock()
    monkeypatch.setattr(scheduler, "telegram_app", SimpleNamespace(bot=fake_bot))
    monkeypatch.setattr(scheduler, "target_chat_id", 999)

    with freeze_time("2026-08-19 00:00:05"):
        await scheduler.run_midnight_daily_note_job()

    sent = fake_bot.send_message.call_args.kwargs["text"]
    assert "2026-08-18" in sent          # 어느 날짜가 실패했는지
    assert "/make_daily_note" in sent    # 사용자가 직접 복구하는 방법


async def test_midnight_job_failure_notice_failing_does_not_escape(monkeypatch):
    save_today_fact("2026-08-18", "테스트 사실")

    async def boom(date_str, today_facts, chat_logs):
        raise RuntimeError("provider 폭발")

    monkeypatch.setattr(scheduler, "generate_daily_note_markdown", boom)
    monkeypatch.setattr(scheduler, "notify_error", AsyncMock())
    monkeypatch.setattr(telegram_utils.asyncio, "sleep", AsyncMock())

    fake_bot = AsyncMock(send_message=AsyncMock(side_effect=NetworkError("끊김")))
    monkeypatch.setattr(scheduler, "telegram_app", SimpleNamespace(bot=fake_bot))
    monkeypatch.setattr(scheduler, "target_chat_id", 999)

    with freeze_time("2026-08-19 00:00:05"):
        await scheduler.run_midnight_daily_note_job()  # 예외가 나면 테스트 실패


async def test_midnight_job_keeps_an_existing_note_when_synthesis_falls_back(monkeypatch):
    # 사용자가 어제 /make_daily_note로 미리 만들어둔 일기가 있는 상태에서 자정 job의
    # 합성이 실패하면, 폴백으로 그걸 덮어쓰는 대신 보존하고 알린다.
    save_today_fact("2026-08-18", "테스트 사실")
    good_note = "# 2026-08-18 일과 기록\n\n## 🌅 오전\n- **07:40 기상**"
    save_daily_note("2026-08-18", good_note)

    async def fake_generate(date_str, today_facts, chat_logs):
        return DailyNote("# 폴백", is_fallback=True)

    monkeypatch.setattr(scheduler, "generate_daily_note_markdown", fake_generate)

    fake_bot = AsyncMock()
    monkeypatch.setattr(scheduler, "telegram_app", SimpleNamespace(bot=fake_bot))
    monkeypatch.setattr(scheduler, "target_chat_id", 999)

    with freeze_time("2026-08-19 00:00:05"):
        await scheduler.run_midnight_daily_note_job()

    assert read_daily_note("2026-08-18") == good_note
    assert "그대로 두었습니다" in fake_bot.send_message.call_args.kwargs["text"]


async def test_midnight_job_invites_followup_after_the_note(monkeypatch):
    # 소급 수정 경로는 진작 있었지만 사용자에게 그 존재가 보이지 않았다. 일기를 막 읽은
    # 직후가 빠진 걸 떠올리기 가장 좋은 순간이라 그때 안내한다 — 반드시 본문 "뒤"에.
    save_today_fact("2026-08-18", "테스트 사실")

    async def fake_generate(date_str, today_facts, chat_logs):
        return DailyNote("# 일기 본문", is_fallback=False)

    monkeypatch.setattr(scheduler, "generate_daily_note_markdown", fake_generate)
    monkeypatch.setattr(scheduler, "save_daily_note_if_not_downgrade",
                        lambda date_str, note: f"/fake/{date_str}.md")

    fake_bot = AsyncMock()
    monkeypatch.setattr(scheduler, "telegram_app", SimpleNamespace(bot=fake_bot))
    monkeypatch.setattr(scheduler, "target_chat_id", 999)

    with freeze_time("2026-08-19 00:00:05"):
        await scheduler.run_midnight_daily_note_job()

    sent = [call.kwargs["text"] for call in fake_bot.send_message.call_args_list]
    assert "# 일기 본문" in sent[0]
    assert sent[-1] == scheduler.DAILY_NOTE_FOLLOWUP


async def test_midnight_job_followup_failure_does_not_look_like_a_failed_note(monkeypatch):
    # 일기 본문은 이미 전달됐는데 후속 안내만 실패했을 때, 바깥 except로 번져
    # "일기를 만들지 못했습니다"라고 잘못 알리면 안 된다.
    save_today_fact("2026-08-18", "테스트 사실")

    async def fake_generate(date_str, today_facts, chat_logs):
        return DailyNote("# 일기 본문", is_fallback=False)

    monkeypatch.setattr(scheduler, "generate_daily_note_markdown", fake_generate)
    monkeypatch.setattr(scheduler, "save_daily_note_if_not_downgrade",
                        lambda date_str, note: f"/fake/{date_str}.md")

    sends = []

    async def flaky_send(text, parse_mode=None):
        sends.append(text)
        if text == scheduler.DAILY_NOTE_FOLLOWUP:
            raise RuntimeError("전송 실패")

    monkeypatch.setattr(scheduler, "_send_to_user", flaky_send)
    monkeypatch.setattr(scheduler, "telegram_app", SimpleNamespace(bot=AsyncMock()))
    monkeypatch.setattr(scheduler, "target_chat_id", 999)

    notified = []
    monkeypatch.setattr(scheduler, "notify_error",
                        AsyncMock(side_effect=lambda *a: notified.append(a)))

    with freeze_time("2026-08-19 00:00:05"):
        await scheduler.run_midnight_daily_note_job()  # 예외가 새어나오면 테스트 실패

    assert any("# 일기 본문" in s for s in sends)
    assert notified == []  # 일기 자체는 성공했으므로 오류 알림은 없어야 한다


# ---------------------------------------------------------------------------
# 체크인 판단 실패 시 재시도
# ---------------------------------------------------------------------------

def _checkin_test_setup(monkeypatch, decision):
    """체크인 job이 전송 단계까지 갈 수 있게 최소한만 채운 셋업."""
    monkeypatch.setattr(scheduler, "get_today_facts", lambda d: [])
    monkeypatch.setattr(scheduler, "get_recent_chat_logs", lambda limit=10: [])
    monkeypatch.setattr(scheduler, "save_chat_message", lambda *a: None)
    monkeypatch.setattr(scheduler, "save_raw_chat_log", lambda *a: None)
    monkeypatch.setattr(scheduler, "telegram_app", SimpleNamespace(bot=AsyncMock()))
    monkeypatch.setattr(scheduler, "target_chat_id", 999)

    async def fake_eval(topic, facts, logs):
        return decision

    monkeypatch.setattr(scheduler, "evaluate_proactive_checkin", fake_eval)


async def test_failed_checkin_schedules_one_retry(monkeypatch):
    # 2026-09-13 22:30 회고 체크인이 DNS 오류로 통째로 사라진 사례 — 하루에 감정을
    # 물어볼 슬롯은 그거 하나뿐이라 조용히 넘기면 안 된다.
    _checkin_test_setup(monkeypatch, {"should_send": False, "message_to_send": "", "failed": True})
    scheduled = []
    monkeypatch.setattr(
        scheduler.scheduler, "add_job", lambda *a, **kw: scheduled.append(kw)
    )

    await scheduler.run_proactive_checkin_job("하루 마무리 회고")

    assert len(scheduled) == 1
    assert scheduled[0]["kwargs"] == {"topic": "하루 마무리 회고", "is_retry": True}


async def test_failed_retry_does_not_schedule_another(monkeypatch):
    # 장애가 길어질 때 20분마다 자라는 job 사슬이 되면 안 된다.
    _checkin_test_setup(monkeypatch, {"should_send": False, "message_to_send": "", "failed": True})
    scheduled = []
    monkeypatch.setattr(
        scheduler.scheduler, "add_job", lambda *a, **kw: scheduled.append(kw)
    )

    await scheduler.run_proactive_checkin_job("하루 마무리 회고", is_retry=True)

    assert scheduled == []


async def test_normal_skip_does_not_schedule_retry(monkeypatch):
    # LLM이 "지금은 말 걸 필요 없다"고 판단한 건 정상 동작이다.
    _checkin_test_setup(monkeypatch, {"should_send": False, "message_to_send": ""})
    scheduled = []
    monkeypatch.setattr(
        scheduler.scheduler, "add_job", lambda *a, **kw: scheduled.append(kw)
    )

    await scheduler.run_proactive_checkin_job("점심 식사 메뉴 확인")

    assert scheduled == []


async def test_successful_checkin_still_sends_after_retry_support(monkeypatch):
    _checkin_test_setup(monkeypatch, {"should_send": True, "message_to_send": "점심 뭐 드셨어요?"})
    sent = []

    async def fake_send(text, parse_mode=None):
        sent.append(text)

    monkeypatch.setattr(scheduler, "_send_to_user", fake_send)
    monkeypatch.setattr(scheduler.scheduler, "add_job", lambda *a, **kw: None)

    await scheduler.run_proactive_checkin_job("점심 식사 메뉴 확인", is_retry=True)

    assert sent == ["점심 뭐 드셨어요?"]


# --- 사용자가 오늘 아무 말도 안 했으면 낮·저녁 체크인은 LLM 호출 없이 건너뛴다 -----


async def _run_checkin_with_today_logs(monkeypatch, topic, today_logs):
    called = []

    async def fake_eval(topic, facts, logs):
        called.append(topic)
        return {"should_send": False, "message_to_send": ""}

    monkeypatch.setattr(scheduler, "evaluate_proactive_checkin", fake_eval)
    monkeypatch.setattr(scheduler, "get_today_chat_logs", lambda date_str: today_logs)
    monkeypatch.setattr(scheduler, "telegram_app", SimpleNamespace(bot=AsyncMock()))
    monkeypatch.setattr(scheduler, "target_chat_id", 999)
    await scheduler.run_proactive_checkin_job(topic)
    return called


async def test_silent_day_skips_lunch_checkin_without_llm_call(monkeypatch):
    bot_only = [{"timestamp": "2026-12-06 09:00:06", "sender": "bot", "message_text": "일요일 아침입니다."}]
    assert await _run_checkin_with_today_logs(monkeypatch, "낮 대화 이어가기", bot_only) == []


async def test_lunch_checkin_runs_once_user_has_spoken(monkeypatch):
    logs = [{"timestamp": "2026-12-07 11:02:44", "sender": "user", "message_text": "오랜만에 출근이다."}]
    assert await _run_checkin_with_today_logs(monkeypatch, "낮 대화 이어가기", logs) == ["낮 대화 이어가기"]


async def test_morning_and_night_checkins_run_even_on_silent_day(monkeypatch):
    assert await _run_checkin_with_today_logs(monkeypatch, "아침 브리핑", []) == ["아침 브리핑"]
    assert await _run_checkin_with_today_logs(monkeypatch, "내일 준비", []) == ["내일 준비"]


def test_only_midday_checkins_skip_when_silent():
    from app.config import CHECKIN_SCHEDULES
    skipping = {s["name"] for s in CHECKIN_SCHEDULES if s.get("skip_if_silent")}
    assert skipping == {"lunch_checkin", "evening_checkin"}
