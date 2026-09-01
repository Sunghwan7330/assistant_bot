import asyncio
from datetime import datetime, timedelta
from apscheduler.schedulers.asyncio import AsyncIOScheduler
from telegram.ext import Application

from config import CHECKIN_SCHEDULES, ALLOWED_TELEGRAM_USER_ID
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
    
    # 3. Schedule Reminder queue check (every 1 minute)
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
            # Send note directly to Telegram
            header = f"📜 **[{date_str} 옵시디언 일기 완결본]**\n\n"
            full_msg = header + markdown_content
            # Split message if exceeds telegram max length (4096)
            if len(full_msg) > 4000:
                await telegram_app.bot.send_message(
                    chat_id=target_chat_id,
                    text=f"📜 **[{date_str} 일과 마감]** 옵시디언 일기가 저장되었습니다!\n\n`{file_path}`"
                )
                await telegram_app.bot.send_message(
                    chat_id=target_chat_id,
                    text=markdown_content[:3900] + "..."
                )
            else:
                await telegram_app.bot.send_message(
                    chat_id=target_chat_id,
                    text=full_msg
                )
    except Exception as e:
        await notify_error(telegram_app, target_chat_id, f"Midnight Daily Note Job Error: {e}")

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
