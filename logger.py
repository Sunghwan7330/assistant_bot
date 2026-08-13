import os
import logging
from logging.handlers import TimedRotatingFileHandler
from config import LOG_DIR, NOTIFY_ERRORS_TO_TELEGRAM, ensure_directories

ensure_directories()

# Setup logger
logger = logging.getLogger("telegram_assistant")
logger.setLevel(logging.INFO)

# Prevent duplicate handlers if re-imported
if not logger.handlers:
    # 1. Console Handler
    console_handler = logging.StreamHandler()
    console_format = logging.Formatter("%(asctime)s - %(name)s - %(levelname)s - %(message)s")
    console_handler.setFormatter(console_format)
    logger.addHandler(console_handler)

    # 2. Daily Rotating File Handler
    log_file_path = os.path.join(LOG_DIR, "app.log")
    file_handler = TimedRotatingFileHandler(
        filename=log_file_path,
        when="midnight",
        interval=1,
        backupCount=30,
        encoding="utf-8"
    )
    file_handler.suffix = "%Y-%m-%d"
    file_format = logging.Formatter("%(asctime)s - %(levelname)s - %(module)s - %(message)s")
    file_handler.setFormatter(file_format)
    logger.addHandler(file_handler)

async def notify_error(bot_app, chat_id: int, error_message: str):
    """
    Sends error notification to Telegram if NOTIFY_ERRORS_TO_TELEGRAM is enabled.
    """
    logger.error(f"[SYSTEM ERROR]: {error_message}")
    if NOTIFY_ERRORS_TO_TELEGRAM and bot_app and chat_id:
        try:
            await bot_app.bot.send_message(
                chat_id=chat_id,
                text=f"⚠️ **[시스템 오류 발생]**\n\n`{error_message[:1000]}`"
            )
        except Exception as e:
            logger.error(f"[Failed to send Telegram error notification]: {e}")
