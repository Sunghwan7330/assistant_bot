import sys
from app.config import (
    TELEGRAM_BOT_TOKEN,
    GEMINI_API_KEY,
    ANTHROPIC_API_KEY,
    LLM_PROVIDER,
    OBSIDIAN_VAULT_PATH,
    ensure_directories,
)
from app.logger import logger
from app.bot import build_bot_app

def warn_if_llm_api_key_missing():
    """
    LLM_PROVIDER에 따라 실제로 쓰이는 키만 검사한다. 예전엔 GEMINI_API_KEY만
    체크해서, LLM_PROVIDER=claude로 돌리는 중이면(ANTHROPIC_API_KEY만 설정하고
    GEMINI_API_KEY는 비워둔 정상적인 구성이어도) 매번 오탐 경고가 떴다.
    """
    if LLM_PROVIDER == "claude":
        if not ANTHROPIC_API_KEY or ANTHROPIC_API_KEY == "your_anthropic_api_key_here":
            logger.warning("⚠️ [주의] LLM_PROVIDER=claude인데 .env 파일에 ANTHROPIC_API_KEY가 설정되지 않았습니다.")
    else:
        if not GEMINI_API_KEY or GEMINI_API_KEY == "your_gemini_api_key_here":
            logger.warning("⚠️ [주의] .env 파일에 GEMINI_API_KEY가 설정되지 않았습니다.")

def main():
    logger.info("=" * 60)
    logger.info("🤖 텔레그램 LLM 능동형 개인 비서 봇 시작 중...")
    logger.info("=" * 60)

    ensure_directories()

    if not TELEGRAM_BOT_TOKEN or TELEGRAM_BOT_TOKEN == "your_telegram_bot_token_here":
        logger.error("❌ [경고] .env 파일에 TELEGRAM_BOT_TOKEN이 설정되지 않았습니다!")
        sys.exit(1)

    warn_if_llm_api_key_missing()

    logger.info(f"📁 Obsidian Vault 경로: {OBSIDIAN_VAULT_PATH}")
    logger.info("🚀 텔레그램 Bot Polling 시작...")

    app = build_bot_app()
    app.run_polling()

if __name__ == "__main__":
    main()
