import asyncio
from datetime import datetime
from telegram import Update
from telegram.error import BadRequest, NetworkError, TimedOut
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
from obsidian_writer import save_daily_note, save_raw_chat_log, is_valid_date_str
from scheduler import init_scheduler, set_target_chat_id, get_target_chat_id
from logger import logger, notify_error

async def is_user_allowed(update: Update) -> bool:
    if not ALLOWED_TELEGRAM_USER_ID:
        return True
    user_id = str(update.effective_user.id)
    return user_id == str(ALLOWED_TELEGRAM_USER_ID)

TELEGRAM_SAFE_CHUNK_LEN = 4000  # 실제 한도(4096)보다 여유를 둔 분할 기준
REPLY_NETWORK_RETRIES = 2       # 네트워크 단절 시 추가 재시도 횟수 (최초 시도 제외)
REPLY_NETWORK_RETRY_DELAY_SEC = 2

async def reply_safely(message, text: str, parse_mode: str = "Markdown"):
    """
    handle_message의 마지막 응답 전송이 그동안 그냥 reply_text(parse_mode="Markdown")
    한 줄이었던 탓에 세 가지로 죽을 수 있었다: (1) 4096자 길이 한도 초과, (2) LLM/사용자
    텍스트에 섞인 Markdown 특수문자로 인한 파싱 실패(BadRequest), (3) 일시적 네트워크
    단절(NetworkError/TimedOut — PTB가 httpx.ConnectError 등을 감싸서 던진다). 셋 다
    handle_message의 바깥 try/except에 잡혀 그 턴의 봇 응답이 사용자에게 통째로 전달되지
    않는 결과로 이어졌다(2026-09-04 20:26 실사례: fact는 저장됐지만 응답 전송만 실패).
    폴링 루프 자체는 PTB가 알아서 재시도하지만 핸들러 안의 개별 reply_text 호출은
    재시도해주지 않으므로, 여기서 길이를 나눠 보내고 파싱 실패 시 평문으로 재시도하고
    네트워크 단절 시 짧게 재시도해 응답 유실을 막는다.
    """
    chunks = [text[i:i + TELEGRAM_SAFE_CHUNK_LEN] for i in range(0, len(text), TELEGRAM_SAFE_CHUNK_LEN)] or [text]
    for chunk in chunks:
        for attempt in range(REPLY_NETWORK_RETRIES + 1):
            try:
                await message.reply_text(chunk, parse_mode=parse_mode)
                break
            except BadRequest as e:
                logger.warning(f"[Markdown 파싱 실패, 평문으로 재전송]: {e}")
                await message.reply_text(chunk)
                break
            except (NetworkError, TimedOut) as e:
                if attempt < REPLY_NETWORK_RETRIES:
                    logger.warning(f"[응답 전송 중 네트워크 오류, {REPLY_NETWORK_RETRY_DELAY_SEC}초 후 재시도 {attempt + 1}/{REPLY_NETWORK_RETRIES}]: {e}")
                    await asyncio.sleep(REPLY_NETWORK_RETRY_DELAY_SEC)
                else:
                    logger.error(f"[응답 전송 재시도 소진, 이번 턴 응답 전달 실패]: {e}")
                    raise

async def start_command(update: Update, context: ContextTypes.DEFAULT_TYPE):
    try:
        if not await is_user_allowed(update):
            return
            
        chat_id = update.effective_chat.id
        set_target_chat_id(chat_id)
        
        welcome_text = (
            "안녕하세요! 당신의 일상을 함께하고 기록하는 **능동형 개인 비서 봇**입니다. 😊\n\n"
            "• 평소처럼 편하게 대화하시면 됩니다.\n"
            "• 매일 자정, 수집된 일과가 **옵시디언 일기**로 자동 기록되어 텔레그램으로 전달됩니다.\n"
            "• 과거 일정(\"어제 XX 만남\", \"8월 10일에 제주도 갔다옴\")을 말씀하시면 과거 일기도 업데이트됩니다.\n\n"
            "명령어 목록:\n"
            "/summary - 오늘 현재까지 수집된 일과 요약 보기\n"
            "/make_daily_note - 지금 즉시 오늘 일기 옵시디언 생성 및 전송\n"
            "/help - 도움말"
        )
        await update.message.reply_text(welcome_text, parse_mode="Markdown")
    except Exception as e:
        await notify_error(context.application, update.effective_chat.id, f"Start command error: {e}")

async def help_command(update: Update, context: ContextTypes.DEFAULT_TYPE):
    try:
        if not await is_user_allowed(update):
            return
        help_text = (
            "💡 **비서 봇 사용 가이드**\n\n"
            "1. **일상 대화**: 출근, 식사, 약속, 기분 등을 자유롭게 공유해 주세요.\n"
            "2. **과거 소급 일기**: \"어제 OO 만났어\" 라고 말하면 과거 날짜의 일기도 자동 업데이트됩니다.\n"
            "3. **과거 검색(RAG)**: \"지난번에 간 식당 어디였지?\" 하고 물어보시면 과거 일기를 검색해 드립니다.\n"
            "4. **스마트 알림**: \"내일 3시에 미팅 알림해줘\" 라고 말해보세요."
        )
        await update.message.reply_text(help_text, parse_mode="Markdown")
    except Exception as e:
        await notify_error(context.application, update.effective_chat.id, f"Help command error: {e}")

async def summary_command(update: Update, context: ContextTypes.DEFAULT_TYPE):
    try:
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
    except Exception as e:
        await notify_error(context.application, update.effective_chat.id, f"Summary command error: {e}")

async def make_daily_note_command(update: Update, context: ContextTypes.DEFAULT_TYPE):
    try:
        if not await is_user_allowed(update):
            return
            
        date_str = datetime.now().strftime("%Y-%m-%d")
        today_facts = get_today_facts(date_str)
        chat_logs = get_today_chat_logs(date_str)
        
        await update.message.reply_text("✍️ 오늘 일기를 옵시디언 문서로 합성 중입니다...")
        
        markdown_content = await generate_daily_note_markdown(date_str, today_facts, chat_logs)
        file_path = save_daily_note(date_str, markdown_content)
        
        reply_msg = f"✅ **일기 작성 완결 및 옵시디언 저장 완료!**\n저장 경로: `{file_path}`\n\n---\n{markdown_content}"
        if len(reply_msg) > 4000:
            await update.message.reply_text(f"✅ **일기 작성 완료!** (`{file_path}`)", parse_mode="Markdown")
            await update.message.reply_text(markdown_content[:3900] + "...")
        else:
            await update.message.reply_text(reply_msg, parse_mode="Markdown")
    except Exception as e:
        await notify_error(context.application, update.effective_chat.id, f"Make daily note error: {e}")

async def handle_message(update: Update, context: ContextTypes.DEFAULT_TYPE):
    try:
        if not await is_user_allowed(update):
            return
            
        user_text = update.message.text
        chat_id = update.effective_chat.id
        set_target_chat_id(chat_id)
        
        today_date_str = datetime.now().strftime("%Y-%m-%d")
        
        # 1. Save raw chat message to Obsidian raw/ directory and DB
        save_chat_message("user", user_text)
        save_raw_chat_log(today_date_str, "user", user_text)
        
        # 2. Prepare context for LLM
        today_facts = get_today_facts(today_date_str)
        recent_history = get_recent_chat_logs(limit=12)
        
        # 3. LLM Process
        result = await process_user_message(user_text, recent_history, today_facts, today_date_str)
        bot_response = result.get("response_text", "감사합니다. 기록해 드릴게요!")
        target_date = result.get("target_date", today_date_str)
        if not is_valid_date_str(target_date):
            logger.warning(f"[target_date invalid] LLM이 잘못된 형식의 target_date를 반환함: {target_date!r} — 오늘 날짜로 대체")
            target_date = today_date_str
        extracted_facts = result.get("extracted_facts", [])
        reminder_intent = result.get("reminder_intent")
        
        # 4. Save extracted facts to target_date
        past_note_updated = False
        # 리스트를 복사해서 쓴다 — 원본(today_facts)을 그대로 참조하면 아래에서
        # append할 때 호출자가 넘긴 today_facts까지 같이 바뀌어버린다.
        target_facts = list(get_today_facts(target_date)) if target_date != today_date_str else list(today_facts)

        for fact in extracted_facts:
            if fact and fact not in target_facts:
                save_today_fact(target_date, fact)
                target_facts.append(fact)  # 같은 턴 안에서 겹치는 fact가 또 나와도 중복 저장되지 않도록 갱신
                logger.info(f"[Fact Extracted for {target_date}]: {fact}")
                if target_date != today_date_str:
                    past_note_updated = True
                    
        # Retroactive update for past date daily note if user mentioned past events
        if past_note_updated:
            updated_facts = get_today_facts(target_date)
            past_chat_logs = get_today_chat_logs(target_date)
            past_md = await generate_daily_note_markdown(target_date, updated_facts, past_chat_logs)
            save_daily_note(target_date, past_md)
            bot_response += f"\n\n📅 **[{target_date} 과거 일기 업데이트]** 수집된 내용이 해당 날짜 일기에 소급 반영되었습니다."

        # 5. Handle Reminder intent if present
        if reminder_intent and isinstance(reminder_intent, dict):
            t_time = reminder_intent.get("target_time")
            c_text = reminder_intent.get("content")
            if t_time and c_text:
                add_reminder(t_time, c_text)
                bot_response += f"\n\n⏰ `{t_time}`에 '{c_text}' 알림이 예약되었습니다."
                
        # 6. Save bot message & reply to Telegram
        save_chat_message("bot", bot_response)
        save_raw_chat_log(today_date_str, "bot", bot_response)
        await reply_safely(update.message, bot_response)
    except Exception as e:
        await notify_error(context.application, update.effective_chat.id, f"Handle message error: {e}")

async def global_error_handler(update: object, context: ContextTypes.DEFAULT_TYPE):
    """
    Catches exceptions that escape individual handlers/jobs (e.g. errors raised
    inside the polling loop itself, which no per-handler try/except can reach).
    Transient network hiccups during long-polling are already retried
    automatically by python-telegram-bot, so they're just logged quietly here
    instead of spamming a full traceback / Telegram notification each time.
    """
    error = context.error
    if isinstance(error, (NetworkError, TimedOut)):
        logger.warning(f"[Network hiccup during polling, PTB will auto-retry]: {error}")
        return

    logger.error("Unhandled exception", exc_info=error)
    chat_id = update.effective_chat.id if isinstance(update, Update) and update.effective_chat else get_target_chat_id()
    if chat_id:
        await notify_error(context.application, chat_id, f"Unhandled error: {error}")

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
    app.add_error_handler(global_error_handler)

    return app
