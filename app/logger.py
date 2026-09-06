import os
import logging
from logging.handlers import TimedRotatingFileHandler
from app.config import LOG_DIR, NOTIFY_ERRORS_TO_TELEGRAM, ensure_directories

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
    운영자용 기술 원문 통로. 항상 로그에 남기고, NOTIFY_ERRORS_TO_TELEGRAM이 켜져
    있을 때만 텔레그램으로도 보낸다 (기본값은 꺼짐).

    이건 "사용자에게 실패를 알리는" 수단이 **아니다**. 기본값이 꺼짐이라 그동안
    핸들러 실패가 사용자에게 전혀 전달되지 않았는데, 그 역할은 bot.apologize_safely가
    맡는다(스위치와 무관하게 항상 사람이 읽을 문장을 보낸다). 여기는 원문을 보고 싶은
    운영자가 켜는 스위치로 남긴다 — 켜면 Conflict 같은 자체 복구되는 에러까지 다
    올라오므로 평소엔 꺼두는 편이 낫다.

    전송은 평문이다. 예전엔 parse_mode 없이 "**[시스템 오류]**" 같은 마크다운 문법을
    넣어 별표가 그대로 보였고, 임의의 예외 문자열을 백틱으로 감싸는 것도 파서를 켜는
    순간 BadRequest가 될 수 있는 모양이었다.
    """
    logger.error(f"[SYSTEM ERROR]: {error_message}")
    if NOTIFY_ERRORS_TO_TELEGRAM and bot_app and chat_id:
        try:
            await bot_app.bot.send_message(
                chat_id=chat_id,
                text=f"⚠️ [시스템 오류 발생]\n\n{error_message[:1000]}"
            )
        except Exception as e:
            logger.error(f"[Failed to send Telegram error notification]: {e}")
