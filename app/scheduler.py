"""
시간에 따라 도는 것 전부. APScheduler가 봇과 같은 asyncio 루프 위에서 네 가지 job을
돌린다: 능동형 체크인(4회/일), 자정 일기 합성, 위키 갱신 점검(09:05), 알림 큐 폴링(1분).

모든 job은 _send_to_user() 하나만 통해 사용자에게 말을 걸고, **전송이 성공한 뒤에야
기록한다** — 순서가 반대면 사용자가 본 적도 없는 봇 발언이 raw/에 남아 다음 위키
compile이 그걸 그날의 일과로 읽어간다.
"""
from datetime import datetime, timedelta
from typing import Optional

from apscheduler.schedulers.asyncio import AsyncIOScheduler
from telegram.ext import Application

from app.config import CHECKIN_SCHEDULES, ALLOWED_TELEGRAM_USER_ID, WIKI_HEALTH_CHECK
from app.database import (
    get_today_facts,
    get_recent_chat_logs,
    get_today_chat_logs,
    save_chat_message,
    get_due_reminders,
    mark_reminder_sent,
    get_job_last_run_date,
    mark_job_run
)
from app.llm_engine import evaluate_proactive_checkin, generate_daily_note_markdown
from app.obsidian_writer import save_daily_note_if_not_downgrade, save_raw_chat_log
from app.telegram_utils import send_long_message
from app.wiki_health import check_wiki_health
from app.logger import logger, notify_error

DATE_FORMAT = "%Y-%m-%d"
TIMESTAMP_FORMAT = "%Y-%m-%d %H:%M:%S"

# job_runs에 남기는 위키 점검의 이름. 재시작 보정이 "오늘 이미 돌았는지"를 이걸로 본다.
WIKI_HEALTH_JOB = "wiki_health_check"
# 보정 실행을 얼마나 미룰지. init_scheduler가 아직 진행 중이라(텔레그램 app 준비 전)
# 곧바로 돌리면 _can_send()가 False로 나와 점검이 그대로 스킵된다.
WIKI_HEALTH_CATCHUP_DELAY_SEC = 30

# 자정 일기 뒤에 따로 보내는 한 줄. 소급 수정 경로(과거 날짜를 말하면 그 날 일기가
# 다시 합성된다)는 진작 있었는데 사용자에게는 그 존재가 보이지 않았다. 일기를 막 읽은
# 직후가 빠진 걸 떠올리기 가장 좋은 순간이라 그때 알린다.
DAILY_NOTE_FOLLOWUP = (
    "빠진 내용이나 덧붙이고 싶은 게 있으면 지금 말씀해 주세요. "
    "말씀해 주시면 그 날짜 일기에 다시 반영해 드립니다."
)

# 체크인 판단(LLM 호출)이 재시도까지 다 실패했을 때, 몇 분 뒤에 딱 한 번 더 시도할지.
# evaluate_proactive_checkin 안의 재시도(5초/15초)는 순간적인 503을 넘기기 위한 것이라
# 네트워크가 몇 분 단위로 끊긴 경우엔 세 번 다 같은 이유로 죽는다 — 2026-09-13 22:30
# 회고 체크인이 DNS 오류로 그렇게 통째로 사라졌고, 그날 감정·소감을 물어볼 기회는
# 하루에 그 슬롯 하나뿐이었다. 20분이면 일시적 장애는 대개 지나가 있고, 체크인 시각이
# 그만큼 밀려도 이 봇의 체크인은 "정각에 와야 하는 알림"이 아니라서 괜찮다.
CHECKIN_RETRY_DELAY_MINUTES = 20

scheduler = AsyncIOScheduler()
telegram_app: Application = None


def _default_target_chat_id() -> Optional[int]:
    """
    target_chat_id는 재시작할 때마다 메모리에서 초기화되는데, 사용자가 재시작 후
    아무 메시지도 보내지 않은 채 스케줄 job(자정 일기, 능동형 체크인)이 먼저 돌면
    보낼 곳을 몰라 조용히 스킵되어 버린다 (실제로 이 문제로 자정 일기가 생성만
    되고 전송되지 않는 일이 있었음). 이 봇은 ALLOWED_TELEGRAM_USER_ID로 지정된
    한 명만 쓰는 개인용 봇이고, 텔레그램 개인 대화방의 chat_id는 상대방 user_id와
    동일하므로 시작 시점에 바로 채워서 첫 메시지를 기다리지 않게 한다.
    """
    if not ALLOWED_TELEGRAM_USER_ID:
        return None
    try:
        return int(ALLOWED_TELEGRAM_USER_ID)
    except ValueError:
        logger.warning(f"[Scheduler]: ALLOWED_TELEGRAM_USER_ID가 숫자가 아닙니다: {ALLOWED_TELEGRAM_USER_ID}")
        return None


target_chat_id: Optional[int] = _default_target_chat_id()


def set_target_chat_id(chat_id: int) -> None:
    global target_chat_id
    target_chat_id = chat_id


def get_target_chat_id() -> Optional[int]:
    return target_chat_id


def _can_send() -> bool:
    """봇 객체와 보낼 곳이 둘 다 준비됐는지. 셋업 전에 job이 먼저 도는 일이 있다."""
    return bool(telegram_app and target_chat_id)


# ---------------------------------------------------------------------------
# 스케줄 등록
# ---------------------------------------------------------------------------

def _register_jobs() -> None:
    scheduler.remove_all_jobs()

    # 1. 능동형 체크인 (하루 4회)
    for sched in CHECKIN_SCHEDULES:
        scheduler.add_job(
            run_proactive_checkin_job,
            'cron',
            hour=sched["hour"],
            minute=sched["minute"],
            kwargs={"topic": sched["topic"]},
            name=sched["name"]
        )

    # 2. 자정 일기 합성 (00:00)
    scheduler.add_job(run_midnight_daily_note_job, 'cron', hour=0, minute=0, name="midnight_daily_note")

    # 3. 위키 갱신 점검 (볼트의 02:00 compile cron이 끝난 뒤)
    scheduler.add_job(
        run_wiki_health_check_job,
        'cron',
        hour=WIKI_HEALTH_CHECK["hour"],
        minute=WIKI_HEALTH_CHECK["minute"],
        name="wiki_health_check"
    )

    # 4. 알림 큐 폴링 (1분마다)
    scheduler.add_job(check_pending_reminders_job, 'interval', minutes=1, name="check_reminders")

    # 5. 재시작으로 건너뛴 오늘치 위키 점검 보정 (아래 _schedule_wiki_health_catchup 참고)
    _schedule_wiki_health_catchup()


def _schedule_wiki_health_catchup() -> None:
    """
    점검 시각이 이미 지났는데 오늘 점검이 아직 안 돌았으면, 잠시 뒤 한 번 돌게 한다.

    APScheduler의 cron은 프로세스가 죽어 있는 동안 지나간 실행을 나중에 메워주지
    않는다(메모리 jobstore라 밀린 실행 자체가 남지 않는다). 그래서 09:05를 걸친
    재시작 한 번이면 그날 위키 점검이 통째로 사라진다 — 하필 그게 가장 필요한 날일
    수 있다. 2026-09-15가 정확히 그랬다: 볼트의 02:00 compile이 429("session limit")로
    통째로 실패했는데, 봇이 09:13에 시작하는 바람에 09:05 점검이 실행되지 않아
    아무도 알림을 못 받았다. 침묵 실패를 잡으라고 만든 점검이 침묵으로 스킵된 것이다.

    "오늘 이미 돌았는지"는 DB(job_runs)에 남긴다 — 프로세스 메모리에 두면 하루에
    여러 번 재시작할 때마다 같은 경고가 반복된다.

    바로 실행하지 않고 job으로 등록만 하는 이유: 이 함수는 scheduler.start() 전에
    동기적으로 불리므로, 여기서 직접 실행해도 아직 돌아가는 이벤트 루프가 없다
    (telegram_app 자체는 이미 준비돼 있다 — init_scheduler 첫 줄에서 바로 설정된다).
    몇 초 뒤로 미루는 건 시작 직후 순간에 바로 쏘지 않게 하는 여유일 뿐이고,
    ALLOWED_TELEGRAM_USER_ID가 비어 target_chat_id가 없는 경우는 이 지연과
    무관하게 실행 시점에 run_wiki_health_check_job() 자신의 _can_send() 체크로
    매번 스킵된다.
    """
    now = datetime.now()
    check_time = now.replace(
        hour=WIKI_HEALTH_CHECK["hour"], minute=WIKI_HEALTH_CHECK["minute"], second=0, microsecond=0
    )
    if now < check_time:
        return  # 아직 오늘 점검 시각 전이라 정규 cron이 알아서 돈다

    today = now.strftime(DATE_FORMAT)
    try:
        already_ran_today = get_job_last_run_date(WIKI_HEALTH_JOB) == today
    except Exception as e:
        # 이 함수는 post_init(init_scheduler) 경로에서 동기적으로 불린다 — PTB의
        # __run()은 post_init 주변에 KeyboardInterrupt/SystemExit 말고는 아무
        # except도 두지 않으므로, 여기서 예외가 새면(sqlite "database is locked" 등)
        # 봇이 폴링을 시작하기도 전에 통째로 죽는다. DB 조회 하나 실패했다고 봇을
        # 못 띄우느니 이번 재시작의 보정만 건너뛴다 — 정규 09:05 cron은 그대로 산다.
        logger.warning(f"[Wiki Health]: 오늘 점검 실행 여부 조회 실패, 보정을 건너뜀: {e}")
        return
    if already_ran_today:
        return  # 오늘 이미 돌았다

    logger.info(f"[Wiki Health]: 오늘 {check_time.strftime('%H:%M')} 점검을 건너뛴 상태로 시작됨 — 잠시 후 보정 실행.")
    scheduler.add_job(
        run_wiki_health_check_job,
        'date',
        run_date=now + timedelta(seconds=WIKI_HEALTH_CATCHUP_DELAY_SEC),
        kwargs={"target_date": today},
        name="wiki_health_catchup"
    )


def init_scheduler(app: Application) -> None:
    global telegram_app
    telegram_app = app

    if target_chat_id:
        logger.info(f"[Scheduler]: target_chat_id 기본값 설정됨 ({target_chat_id})")
    else:
        logger.warning("[Scheduler]: target_chat_id 미설정. ALLOWED_TELEGRAM_USER_ID를 확인하세요. 사용자가 메시지를 보낼 때까지 능동형 알림/자정 일기 전송이 스킵됩니다.")

    if scheduler.running:
        return

    _register_jobs()
    scheduler.start()
    logger.info("[Scheduler]: APScheduler initialized successfully.")


# ---------------------------------------------------------------------------
# 전송 헬퍼
# ---------------------------------------------------------------------------

async def _send_to_user(text: str, parse_mode: Optional[str] = None) -> None:
    """
    스케줄 job이 사용자에게 말을 거는 유일한 통로. 네 job(체크인/자정 일기/위키 점검/
    알림)이 전부 여기를 지나므로 telegram_utils.send_long_message의 보호 — 4000자
    분할, Markdown 파싱 실패 시 평문 재전송, 네트워크 오류 시 2초 간격 2회 재시도 —
    를 똑같이 받는다. 예전엔 체크인과 알림만 bot.send_message를 직접 불러서 이 보호를
    하나도 못 받았다 (로그에 폴링 중 네트워크 끊김이 23건 있으니 실재하는 경로다).

    재시도까지 소진되면 send_long_message가 예외를 올린다 — 호출자는 그걸 그대로
    전파시켜서 "전송 실패했으면 저장도 하지 않는다"를 지키게 한다.
    """
    async def _send(chunk: str, pm: Optional[str]) -> None:
        await telegram_app.bot.send_message(chat_id=target_chat_id, text=chunk, parse_mode=pm)

    await send_long_message(_send, text, parse_mode=parse_mode)


async def _notify_user_safely(text: str) -> None:
    """
    이미 실패를 처리하는 중(except 블록)에 사용자에게 안내를 보낸다. 여기서 또
    예외가 나면 job의 except 밖으로 새어나가 APScheduler 로그에만 남으므로 삼킨다.
    """
    if not _can_send():
        return
    try:
        await _send_to_user(text, parse_mode=None)
    except Exception as e:
        logger.warning(f"[오류 안내 전송 실패]: {e}")


# ---------------------------------------------------------------------------
# Job 1. 능동형 체크인
# ---------------------------------------------------------------------------

def _schedule_checkin_retry(topic: str) -> None:
    """
    실패한 체크인을 CHECKIN_RETRY_DELAY_MINUTES 뒤에 한 번만 다시 돌리도록 일회성 job을
    건다. 재시도분은 is_retry=True로 들어가므로 또 실패해도 다시 걸지 않는다 — 장애가
    길어질 때 20분마다 무한히 자라는 job 사슬이 되지 않게 하려는 것.
    """
    run_date = datetime.now() + timedelta(minutes=CHECKIN_RETRY_DELAY_MINUTES)
    scheduler.add_job(
        run_proactive_checkin_job,
        "date",
        run_date=run_date,
        kwargs={"topic": topic, "is_retry": True},
        name=f"checkin_retry:{topic}",
    )
    logger.warning(
        f"[Scheduler]: 체크인 판단 실패({topic}). "
        f"{run_date.strftime(TIMESTAMP_FORMAT)}에 한 번 더 시도합니다."
    )


def _skips_when_silent(topic: str) -> bool:
    """이 주제의 체크인이 '오늘 사용자가 아무 말도 안 했으면 건너뛰기' 대상인지."""
    return any(s["topic"] == topic and s.get("skip_if_silent") for s in CHECKIN_SCHEDULES)


def _user_spoke_today(date_str: str) -> bool:
    return any(log["sender"] == "user" for log in get_today_chat_logs(date_str))


async def run_proactive_checkin_job(topic: str, is_retry: bool = False):
    if not _can_send():
        logger.info(f"[Scheduler]: Target chat_id not set yet. Skipping checkin: {topic}")
        return

    try:
        date_str = datetime.now().strftime(DATE_FORMAT)
        # 답이 안 올 게 뻔한 체크인은 LLM에게 묻지도 않는다 — 프롬프트로 "보내지 마"를
        # 맡기면 모델은 거의 항상 뭔가 보내고, 그게 하루 네 번의 비슷한 인사가 됐다.
        if _skips_when_silent(topic) and not _user_spoke_today(date_str):
            logger.info(f"[Scheduler]: 오늘 사용자 메시지가 없어 체크인 건너뜀: {topic}")
            return
        decision = await evaluate_proactive_checkin(topic, get_today_facts(date_str), get_recent_chat_logs(limit=10))

        # "보내지 않기로 판단함"과 "판단 자체를 못 함"은 다르다. 전자는 정상 동작이라
        # 그냥 넘어가지만, 후자는 그 시간대의 체크인이 통째로 사라진 것이므로 한 번 더
        # 시도한다 (evaluate_proactive_checkin이 failed 플래그로 구분해서 준다).
        if decision.get("failed"):
            if not is_retry:
                _schedule_checkin_retry(topic)
            else:
                logger.error(f"[Scheduler]: 체크인 재시도도 실패({topic}). 이번 체크인은 건너뜁니다.")
            return

        if not (decision.get("should_send") and decision.get("message_to_send")):
            return

        msg = decision["message_to_send"]
        # 전송이 먼저, 기록이 나중이다. 반대 순서였을 때는 전송이 실패해도
        # raw/에 이미 적힌 뒤라, 사용자가 본 적도 없는 봇 발언을 다음 02:00
        # compile이 그날의 일과로 읽어 위키에 적어 넣었다.
        await _send_to_user(msg)
        save_chat_message("bot", msg)
        save_raw_chat_log(date_str, "bot", msg)
        logger.info(f"[Scheduler Proactive Sent]: {msg}")
    except Exception as e:
        await notify_error(telegram_app, target_chat_id, f"Proactive Checkin Job Error: {e}")


# ---------------------------------------------------------------------------
# Job 2. 자정 일기
# ---------------------------------------------------------------------------

async def run_midnight_daily_note_job():
    # date_str은 try 밖에서 만든다 — 실패 안내 문구에 날짜를 넣어야 하는데,
    # try 안에서 만들면 except에서 아직 바인딩 안 된 이름일 수 있다.
    date_str = (datetime.now() - timedelta(days=1)).strftime(DATE_FORMAT)
    try:
        today_facts = get_today_facts(date_str)
        chat_logs = get_today_chat_logs(date_str)

        if not today_facts and not chat_logs:
            logger.info(f"[Midnight Job]: No facts or logs for {date_str}. Skipping.")
            return

        note = await generate_daily_note_markdown(date_str, today_facts, chat_logs)
        file_path = save_daily_note_if_not_downgrade(date_str, note)
        if file_path is None:
            # 합성이 폴백으로 떨어졌는데 이미 일기가 있는 경우 — 보통은 사용자가 어제
            # /make_daily_note로 미리 만들어둔 상황이다. 덮어쓰지 않고 알리기만 한다.
            logger.warning(f"[Midnight Job]: {date_str} 합성이 폴백으로 떨어져 기존 일기를 보존함.")
            await _notify_user_safely(
                f"⚠️ {date_str} 일기를 다시 합성하지 못해 기존 일기를 그대로 두었습니다.\n"
                "수집된 일과는 남아 있으니 /make_daily_note 로 다시 만들 수 있습니다."
            )
            return

        logger.info(f"[Midnight Job]: Daily Note generated and saved to {file_path}")

        if _can_send():
            # 자정 일기는 의도적으로 평문(parse_mode=None)으로 보낸다 — LLM이 생성한
            # 마크다운을 텔레그램 파서에 그대로 태우면 이스케이프 안 된 특수문자로
            # BadRequest가 날 수 있어서다. 예전엔 4000자 넘으면 [:3900]+"..."로 뒷부분을
            # 잘라 버렸는데, send_long_message로 바꿔서 내용 손실 없이 여러 메시지로
            # 나눠 보내고 네트워크 재시도 보호도 같이 받는다 (handle_message의
            # reply_safely와 동일한 헬퍼).
            header = f"📜 **[{date_str} 옵시디언 일기 완결본]**\n\n"
            await _send_to_user(header + note.markdown, parse_mode=None)
            # 후속 안내는 따로 보낸다 — 일기가 4000자를 넘어 여러 조각으로 나뉘어도
            # 항상 맨 마지막에 오게 하려는 것. 이 안내가 실패해도 일기 본문은 이미
            # 전달됐으므로, 바깥 except의 "일기를 만들지 못했습니다" 안내로 번지지
            # 않도록 여기서 삼키고 로그만 남긴다.
            try:
                await _send_to_user(DAILY_NOTE_FOLLOWUP, parse_mode=None)
            except Exception as e:
                logger.warning(f"[Midnight Job]: 일기 후속 안내 전송 실패: {e}")
    except Exception as e:
        await notify_error(telegram_app, target_chat_id, f"Midnight Daily Note Job Error: {e}")
        # 이 봇의 본 산출물이다. 실패하면 사용자는 아침에 일기가 안 온 것만 보고
        # 이유를 알 수 없으므로, 기술 원문(notify_error, 기본값 꺼짐)과 별개로
        # 사람이 읽을 안내와 복구 방법을 항상 보낸다.
        await _notify_user_safely(
            f"⚠️ {date_str} 일기를 자동으로 만들지 못했습니다.\n"
            f"수집된 일과는 그대로 남아 있으니 /make_daily_note 로 다시 만들 수 있습니다."
        )


# ---------------------------------------------------------------------------
# Job 3. 위키 갱신 점검
# ---------------------------------------------------------------------------

async def run_wiki_health_check_job(target_date: Optional[str] = None):
    """
    위키가 갱신되고 있는지 하루 한 번 확인하고, 문제가 있으면 알린다. 판단 로직은
    wiki_health.check_wiki_health에 있고 여기서는 전달만 한다.

    target_date: job_runs에 "이 날짜 점검이 돌았다"고 남길 날짜(YYYY-MM-DD). 정규
    09:05 cron은 넘기지 않는다 — 실행 시각이 곧 그 날짜라 datetime.now()로 충분하다.
    _schedule_wiki_health_catchup의 보정 job은 스케줄링 시점에 결정한 날짜를 여기로
    넘긴다 — 이 job이 몇 초 뒤 자정을 걸쳐 다음날로 넘어가서 실행되면 datetime.now()가
    가리키는 날짜가 애초에 보정하려던 날짜와 달라지기 때문이다. 예: 23:59:45 재시작 →
    30초 뒤 보정이 00:00:15에 실행 — target_date 없이 기록하면 하루 전 날짜의 점검은
    "여전히 안 돈 것"으로 영영 남고, 대신 다음날 날짜가 "이미 돌았다"로 기록돼 그날
    09:05의 진짜 점검이 재시작과 겹칠 경우 스킵될 수 있다.

    체크인/알림과 달리 save_raw_chat_log를 **일부러 호출하지 않는다** — raw/는 위키
    compile의 입력이라, 여기에 "위키 compile이 실패했다"는 메시지를 남기면 그 다음
    compile이 그걸 그날의 일과로 읽어 위키에 적어 넣는다. 사용자의 일기에 남을 내용이
    아니다. 반면 chat_logs에는 남긴다 — 사용자가 "무슨 소리야?"라고 되물었을 때 봇이
    자기가 방금 무슨 말을 했는지 알아야 하기 때문(get_recent_chat_logs가 대화 맥락으로
    쓴다).
    """
    if not _can_send():
        logger.info("[Wiki Health]: Target chat_id not set yet. Skipping check.")
        return

    date_str = target_date or datetime.now().strftime(DATE_FORMAT)

    try:
        message = check_wiki_health()
        if not message:
            logger.info("[Wiki Health]: 위키 갱신 상태 정상.")
            mark_job_run(WIKI_HEALTH_JOB, date_str)
            return

        # LLM이 만든 문구가 아니라 우리가 만든 문구지만, compile 로그의 원문 에러 메시지가
        # 그대로 섞여 들어오므로(마크다운 특수문자 포함 가능) 평문으로 보낸다.
        await _send_to_user(message, parse_mode=None)
        # 전송 바로 다음, 다른 기록보다 먼저 돌았다고 표시한다 — 다른 job들과 같은
        # "전송 -> 완료 표시 -> 나머지 기록" 순서다(check_pending_reminders_job 참고).
        # save_chat_message가 실패해도 사용자는 이미 알림을 받았으니, 그 순서가
        # 반대였다면 재시작 때 오늘 점검이 "안 돈 것"으로 남아 같은 알림이 또
        # 발송됐을 것이다. _send_to_user가 실패하면 여기까지 오지 않으므로
        # mark_job_run 자체는 여전히 안 불리고, 다음 재시작 때 보정 대상이 된다.
        mark_job_run(WIKI_HEALTH_JOB, date_str)
        save_chat_message("bot", message)
        logger.warning(f"[Wiki Health]: 이상 감지, 사용자에게 알림 — {message.splitlines()[2]}")
    except Exception as e:
        await notify_error(telegram_app, target_chat_id, f"Wiki Health Check Job Error: {e}")


# ---------------------------------------------------------------------------
# Job 4. 알림 큐
# ---------------------------------------------------------------------------

async def check_pending_reminders_job():
    """
    1분마다 도래한 알림을 보낸다. 순서(전송 -> is_sent 표시 -> 기록)와 알림별
    try/except 둘 다 의도적이다.

    이전엔 "기록 -> 전송 -> is_sent 표시" 순서에 for문 전체를 감싼 try 하나뿐이라,
    전송이 한 번 실패하면 (1) 사용자가 못 본 알림이 raw/에 남아 다음 02:00 compile에
    그날의 일과로 위키에 들어가고, (2) is_sent가 0인 채라 1분 뒤 같은 알림이 또
    저장되고 또 실패해서, 텔레그램이 30분 끊기면 raw/에 같은 줄이 30개 쌓였으며,
    (3) 첫 알림에서 튄 예외가 for문을 빠져나가 같은 시각의 나머지 알림까지 통째로
    건너뛰었다. 전송이 성공해야만 기록하고, 실패는 그 알림 하나만 남긴 채 다음
    알림으로 넘어간다 — 실패한 알림은 is_sent가 0이니 다음 분에 다시 시도된다.

    _send_to_user가 평문(parse_mode=None)으로 보내므로 문구에 마크다운 기호를 쓰지
    않는다 — 예전 "⏰ **[알림]**"은 별표가 그대로 화면에 보였다.
    """
    if not _can_send():
        return

    now = datetime.now()
    try:
        due_list = get_due_reminders(now.strftime(TIMESTAMP_FORMAT))
    except Exception as e:
        logger.error(f"[Check Reminders Error]: 알림 큐 조회 실패: {e}")
        return

    for rem in due_list:
        msg = f"⏰ [알림] {rem['content']}"
        try:
            await _send_to_user(msg, parse_mode=None)
            mark_reminder_sent(rem["id"])
            save_chat_message("bot", msg)
            save_raw_chat_log(datetime.now().strftime(DATE_FORMAT), "bot", msg)
            logger.info(f"[Reminder Sent]: {rem['content']}")
        except Exception as e:
            logger.error(f"[Check Reminders Error]: 알림 {rem['id']} 전송 실패, 다음 분에 재시도: {e}")
