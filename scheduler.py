import asyncio
from datetime import datetime, timedelta
from apscheduler.schedulers.asyncio import AsyncIOScheduler
from telegram.ext import Application

from config import CHECKIN_SCHEDULES, ALLOWED_TELEGRAM_USER_ID, WIKI_HEALTH_CHECK
from database import (
    get_today_facts,
    get_recent_chat_logs,
    get_today_chat_logs,
    save_chat_message,
    get_due_reminders,
    mark_reminder_sent
)
from llm_engine import evaluate_proactive_checkin, generate_daily_note_markdown
from obsidian_writer import save_daily_note, save_raw_chat_log
from telegram_utils import send_long_message
from wiki_health import check_wiki_health
from logger import logger, notify_error

scheduler = AsyncIOScheduler()
telegram_app: Application = None

def _default_target_chat_id() -> int:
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

target_chat_id: int = _default_target_chat_id()

def init_scheduler(app: Application):
    global telegram_app
    telegram_app = app

    if target_chat_id:
        logger.info(f"[Scheduler]: target_chat_id 기본값 설정됨 ({target_chat_id})")
    else:
        logger.warning("[Scheduler]: target_chat_id 미설정. ALLOWED_TELEGRAM_USER_ID를 확인하세요. 사용자가 메시지를 보낼 때까지 능동형 알림/자정 일기 전송이 스킵됩니다.")

    if scheduler.running:
        return

    scheduler.remove_all_jobs()
    
    # 1. Schedule proactive checkins
    for sched in CHECKIN_SCHEDULES:
        scheduler.add_job(
            run_proactive_checkin_job,
            'cron',
            hour=sched["hour"],
            minute=sched["minute"],
            kwargs={"topic": sched["topic"]},
            name=sched["name"]
        )
        
    # 2. Schedule Midnight Daily Note synthesis (00:00)
    scheduler.add_job(
        run_midnight_daily_note_job,
        'cron',
        hour=0,
        minute=0,
        name="midnight_daily_note"
    )
    
    # 3. Schedule wiki health check (once a day, after the vault's 02:00 compile cron)
    scheduler.add_job(
        run_wiki_health_check_job,
        'cron',
        hour=WIKI_HEALTH_CHECK["hour"],
        minute=WIKI_HEALTH_CHECK["minute"],
        name="wiki_health_check"
    )

    # 4. Schedule Reminder queue check (every 1 minute)
    scheduler.add_job(
        check_pending_reminders_job,
        'interval',
        minutes=1,
        name="check_reminders"
    )
    
    scheduler.start()
    logger.info("[Scheduler]: APScheduler initialized successfully.")

def set_target_chat_id(chat_id: int):
    global target_chat_id
    target_chat_id = chat_id

def get_target_chat_id() -> int:
    return target_chat_id

async def run_proactive_checkin_job(topic: str):
    if not telegram_app or not target_chat_id:
        logger.info(f"[Scheduler]: Target chat_id not set yet. Skipping checkin: {topic}")
        return
        
    try:
        date_str = datetime.now().strftime("%Y-%m-%d")
        today_facts = get_today_facts(date_str)
        recent_logs = get_recent_chat_logs(limit=10)
        
        res = await evaluate_proactive_checkin(topic, today_facts, recent_logs)
        if res.get("should_send") and res.get("message_to_send"):
            msg = res["message_to_send"]
            save_chat_message("bot", msg)
            save_raw_chat_log(date_str, "bot", msg)
            await telegram_app.bot.send_message(chat_id=target_chat_id, text=msg)
            logger.info(f"[Scheduler Proactive Sent]: {msg}")
    except Exception as e:
        await notify_error(telegram_app, target_chat_id, f"Proactive Checkin Job Error: {e}")

async def run_midnight_daily_note_job():
    try:
        # Yesterday's date
        yesterday = datetime.now() - timedelta(days=1)
        date_str = yesterday.strftime("%Y-%m-%d")
        
        today_facts = get_today_facts(date_str)
        chat_logs = get_today_chat_logs(date_str)
        
        if not today_facts and not chat_logs:
            logger.info(f"[Midnight Job]: No facts or logs for {date_str}. Skipping.")
            return
            
        markdown_content = await generate_daily_note_markdown(date_str, today_facts, chat_logs)
        file_path = save_daily_note(date_str, markdown_content)
        logger.info(f"[Midnight Job]: Daily Note generated and saved to {file_path}")
        
        if telegram_app and target_chat_id:
            # 자정 일기는 의도적으로 평문(parse_mode=None)으로 보낸다 — LLM이 생성한
            # 마크다운을 텔레그램 파서에 그대로 태우면 이스케이프 안 된 특수문자로
            # BadRequest가 날 수 있어서다. 예전엔 4000자 넘으면 [:3900]+"..."로 뒷부분을
            # 잘라 버렸는데, send_long_message로 바꿔서 내용 손실 없이 여러 메시지로
            # 나눠 보내고 네트워크 재시도 보호도 같이 받는다 (handle_message의
            # reply_safely와 동일한 헬퍼).
            header = f"📜 **[{date_str} 옵시디언 일기 완결본]**\n\n"

            async def _send(chunk: str, parse_mode):
                await telegram_app.bot.send_message(chat_id=target_chat_id, text=chunk, parse_mode=parse_mode)

            await send_long_message(_send, header + markdown_content, parse_mode=None)
    except Exception as e:
        await notify_error(telegram_app, target_chat_id, f"Midnight Daily Note Job Error: {e}")

async def run_wiki_health_check_job():
    """
    위키가 갱신되고 있는지 하루 한 번 확인하고, 문제가 있으면 알린다. 판단 로직은
    wiki_health.check_wiki_health에 있고 여기서는 전달만 한다.

    체크인/알림과 달리 save_raw_chat_log를 **일부러 호출하지 않는다** — raw/는 위키
    compile의 입력이라, 여기에 "위키 compile이 실패했다"는 메시지를 남기면 그 다음
    compile이 그걸 그날의 일과로 읽어 위키에 적어 넣는다. 사용자의 일기에 남을 내용이
    아니다. 반면 chat_logs에는 남긴다 — 사용자가 "무슨 소리야?"라고 되물었을 때 봇이
    자기가 방금 무슨 말을 했는지 알아야 하기 때문(get_recent_chat_logs가 대화 맥락으로
    쓴다).
    """
    if not telegram_app or not target_chat_id:
        logger.info("[Wiki Health]: Target chat_id not set yet. Skipping check.")
        return

    try:
        message = check_wiki_health()
        if not message:
            logger.info("[Wiki Health]: 위키 갱신 상태 정상.")
            return

        save_chat_message("bot", message)
        # LLM이 만든 문구가 아니라 우리가 만든 문구지만, compile 로그의 원문 에러 메시지가
        # 그대로 섞여 들어오므로(마크다운 특수문자 포함 가능) 평문으로 보낸다.
        async def _send(chunk: str, parse_mode):
            await telegram_app.bot.send_message(chat_id=target_chat_id, text=chunk, parse_mode=parse_mode)

        await send_long_message(_send, message, parse_mode=None)
        logger.warning(f"[Wiki Health]: 이상 감지, 사용자에게 알림 — {message.splitlines()[2]}")
    except Exception as e:
        await notify_error(telegram_app, target_chat_id, f"Wiki Health Check Job Error: {e}")


async def check_pending_reminders_job():
    if not telegram_app or not target_chat_id:
        return
        
    try:
        now_iso = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
        due_list = get_due_reminders(now_iso)
        for rem in due_list:
            msg = f"⏰ **[알림]** {rem['content']}"
            date_str = datetime.now().strftime("%Y-%m-%d")
            save_chat_message("bot", msg)
            save_raw_chat_log(date_str, "bot", msg)
            await telegram_app.bot.send_message(chat_id=target_chat_id, text=msg)
            mark_reminder_sent(rem["id"])
            logger.info(f"[Reminder Sent]: {rem['content']}")
    except Exception as e:
        logger.error(f"[Check Reminders Error]: {e}")
