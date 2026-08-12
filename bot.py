from datetime import datetime
from telegram import Update
from telegram.ext import (
    Application,
    CommandHandler,
    MessageHandler,
    ContextTypes,
    filters
)

from config import TELEGRAM_BOT_TOKEN, ALLOWED_TELEGRAM_USER_ID
from database import (
    init_db,
    save_chat_message,
    get_recent_chat_logs,
    get_today_facts,
    save_today_fact,
    add_reminder,
    get_today_chat_logs
)
from llm_engine import process_user_message, generate_daily_note_markdown
from obsidian_writer import save_daily_note
from scheduler import init_scheduler, set_target_chat_id

async def is_user_allowed(update: Update) -> bool:
    if not ALLOWED_TELEGRAM_USER_ID:
        return True
    user_id = str(update.effective_user.id)
    return user_id == str(ALLOWED_TELEGRAM_USER_ID)

async def start_command(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if not await is_user_allowed(update):
        return
        
    chat_id = update.effective_chat.id
    set_target_chat_id(chat_id)
    
    welcome_text = (
        "안녕하세요! 당신의 일상을 함께하고 기록하는 **능동형 개인 비서 봇**입니다. 😊\n\n"
        "• 평소처럼 편하게 대화하시면 됩니다.\n"
        "• 정해진 시각에 필요한 정보를 먼저 물어보기도 합니다.\n"
        "• 매일 자정, 수집된 일과가 **옵시디언 일기**로 자동 기록됩니다.\n\n"
        "명령어 목록:\n"
        "/summary - 오늘 현재까지 수집된 일과 요약 보기\n"
        "/make_daily_note - 지금 즉시 오늘 일기 옵시디언 생성\n"
        "/help - 도움말"
    )
    await update.message.reply_text(welcome_text, parse_mode="Markdown")

async def help_command(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if not await is_user_allowed(update):
        return
    help_text = (
        "💡 **비서 봇 사용 가이드**\n\n"
        "1. **일상 대화 및 질문**: 출근, 점심 메뉴, 저녁 일정 등 편하게 말씀해 주세요.\n"
        "2. **능동 질문**: 봇이 필요한 정보가 있을 때 먼저 메시지를 보냅니다.\n"
        "3. **과거 검색(RAG)**: \"지난번에 간 식당 어디였지?\" 하고 물어보시면 옵시디언 일기를 검색해 답해드립니다.\n"
        "4. **알림 설정**: \"내일 3시에 미팅 알림해줘\" 라고 말해보세요."
    )
    await update.message.reply_text(help_text, parse_mode="Markdown")

async def summary_command(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if not await is_user_allowed(update):
        return
        
    date_str = datetime.now().strftime("%Y-%m-%d")
    facts = get_today_facts(date_str)
    
    if not facts:
        await update.message.reply_text(f"📝 **[{date_str}]** 아직 오늘 수집된 일과 정보가 없습니다.")
        return
        
    summary_text = f"📝 **[{date_str}] 오늘 수집된 일과 정보**:\n\n"
    summary_text += "\n".join([f"• {f}" for f in facts])
    await update.message.reply_text(summary_text, parse_mode="Markdown")

async def make_daily_note_command(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if not await is_user_allowed(update):
        return
        
    date_str = datetime.now().strftime("%Y-%m-%d")
    today_facts = get_today_facts(date_str)
    chat_logs = get_today_chat_logs(date_str)
    
    await update.message.reply_text("✍️ 오늘 일기를 옵시디언 문서로 작성 중입니다...")
    
    markdown_content = generate_daily_note_markdown(date_str, today_facts, chat_logs)
    file_path = save_daily_note(date_str, markdown_content)
    
    await update.message.reply_text(
        f"✅ **일기 작성 완료!**\n저장 경로: `{file_path}`",
        parse_mode="Markdown"
    )

async def handle_message(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if not await is_user_allowed(update):
        return
        
    user_text = update.message.text
    chat_id = update.effective_chat.id
    set_target_chat_id(chat_id)
    
    # 1. Save user chat message
    save_chat_message("user", user_text)
    
    # 2. Prepare context for LLM
    date_str = datetime.now().strftime("%Y-%m-%d")
    today_facts = get_today_facts(date_str)
    recent_history = get_recent_chat_logs(limit=12)
    
    # 3. LLM Process
    result = process_user_message(user_text, recent_history, today_facts, date_str)
    bot_response = result.get("response_text", "무슨 말씀이신지 잘 이해하지 못했습니다.")
    extracted_facts = result.get("extracted_facts", [])
    reminder_intent = result.get("reminder_intent")
    
    # 4. Save extracted facts
    for fact in extracted_facts:
        if fact and fact not in today_facts:
            save_today_fact(date_str, fact)
            print(f"[Fact Extracted]: {fact}")
            
    # 5. Handle Reminder intent if present
    if reminder_intent and isinstance(reminder_intent, dict):
        t_time = reminder_intent.get("target_time")
        c_text = reminder_intent.get("content")
        if t_time and c_text:
            add_reminder(t_time, c_text)
            bot_response += f"\n\n⏰ `{t_time}`에 '{c_text}' 알림이 설정되었습니다."
            
    # 6. Save bot message & reply to Telegram
    save_chat_message("bot", bot_response)
    await update.message.reply_text(bot_response, parse_mode="Markdown")

async def post_init(app: Application):
    init_scheduler(app)

def build_bot_app() -> Application:
    init_db()
    
    app = Application.builder().token(TELEGRAM_BOT_TOKEN).post_init(post_init).build()
    
    app.add_handler(CommandHandler("start", start_command))
    app.add_handler(CommandHandler("help", help_command))
    app.add_handler(CommandHandler("summary", summary_command))
    app.add_handler(CommandHandler("make_daily_note", make_daily_note_command))
    app.add_handler(MessageHandler(filters.TEXT & ~filters.COMMAND, handle_message))
    
    return app
