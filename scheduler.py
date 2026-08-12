import asyncio
from datetime import datetime, timedelta
from apscheduler.schedulers.asyncio import AsyncIOScheduler
from telegram.ext import Application

from config import CHECKIN_SCHEDULES
from database import (
    get_today_facts,
    get_recent_chat_logs,
    get_today_chat_logs,
    save_chat_message,
    get_due_reminders,
    mark_reminder_sent
)
from llm_engine import evaluate_proactive_checkin, generate_daily_note_markdown
from obsidian_writer import save_daily_note

scheduler = AsyncIOScheduler()
telegram_app: Application = None
target_chat_id: int = None

def init_scheduler(app: Application):
    global telegram_app
    telegram_app = app
    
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
    print("[Scheduler]: APScheduler initialized successfully.")

def set_target_chat_id(chat_id: int):
    global target_chat_id
    target_chat_id = chat_id

async def run_proactive_checkin_job(topic: str):
    if not telegram_app or not target_chat_id:
        print(f"[Scheduler]: Target chat_id not set yet. Skipping checkin: {topic}")
        return
        
    date_str = datetime.now().strftime("%Y-%m-%d")
    today_facts = get_today_facts(date_str)
    recent_logs = get_recent_chat_logs(limit=10)
    
    res = evaluate_proactive_checkin(topic, today_facts, recent_logs)
    if res.get("should_send") and res.get("message_to_send"):
        msg = res["message_to_send"]
        save_chat_message("bot", msg)
        await telegram_app.bot.send_message(chat_id=target_chat_id, text=msg)
        print(f"[Scheduler Proactive Sent]: {msg}")

async def run_midnight_daily_note_job():
    # Yesterday's date
    yesterday = datetime.now() - timedelta(days=1)
    date_str = yesterday.strftime("%Y-%m-%d")
    
    today_facts = get_today_facts(date_str)
    chat_logs = get_today_chat_logs(date_str)
    
    if not today_facts and not chat_logs:
        print(f"[Midnight Job]: No facts or logs for {date_str}. Skipping.")
        return
        
    markdown_content = generate_daily_note_markdown(date_str, today_facts, chat_logs)
    file_path = save_daily_note(date_str, markdown_content)
    print(f"[Midnight Job]: Daily Note generated and saved to {file_path}")
    
    if telegram_app and target_chat_id:
        await telegram_app.bot.send_message(
            chat_id=target_chat_id,
            text=f"📜 **[{date_str} 일과 마감]** 오늘 하루 일기가 옵시디언에 기록되었습니다!"
        )

async def check_pending_reminders_job():
    if not telegram_app or not target_chat_id:
        return
        
    now_iso = datetime.now().isoformat()
    due_list = get_due_reminders(now_iso)
    for rem in due_list:
        msg = f"⏰ **[알림]** {rem['content']}"
        save_chat_message("bot", msg)
        await telegram_app.bot.send_message(chat_id=target_chat_id, text=msg)
        mark_reminder_sent(rem["id"])
