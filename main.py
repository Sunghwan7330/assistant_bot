import sys
from config import TELEGRAM_BOT_TOKEN, GEMINI_API_KEY, OBSIDIAN_VAULT_PATH, ensure_directories
from logger import logger
from bot import build_bot_app

def main():
    logger.info("=" * 60)
    logger.info("🤖 텔레그램 LLM 능동형 개인 비서 봇 시작 중...")
    logger.info("=" * 60)
    
    ensure_directories()
    
    if not TELEGRAM_BOT_TOKEN or TELEGRAM_BOT_TOKEN == "your_telegram_bot_token_here":
        logger.error("❌ [경고] .env 파일에 TELEGRAM_BOT_TOKEN이 설정되지 않았습니다!")
        sys.exit(1)
        
    if not GEMINI_API_KEY or GEMINI_API_KEY == "your_gemini_api_key_here":
        logger.warning("⚠️ [주의] .env 파일에 GEMINI_API_KEY가 설정되지 않았습니다.")
        
    logger.info(f"📁 Obsidian Vault 경로: {OBSIDIAN_VAULT_PATH}")
    logger.info("🚀 텔레그램 Bot Polling 시작...")
    
    app = build_bot_app()
    app.run_polling()

if __name__ == "__main__":
    main()
