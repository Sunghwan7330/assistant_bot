import sys
import logging
from config import TELEGRAM_BOT_TOKEN, GEMINI_API_KEY, OBSIDIAN_VAULT_PATH, ensure_directories
from bot import build_bot_app

logging.basicConfig(
    format="%(asctime)s - %(name)s - %(levelname)s - %(message)s",
    level=logging.INFO
)

def main():
    print("=" * 60)
    print("🤖 텔레그램 LLM 능동형 개인 비서 봇 시작 중...")
    print("=" * 60)
    
    ensure_directories()
    
    if not TELEGRAM_BOT_TOKEN or TELEGRAM_BOT_TOKEN == "your_telegram_bot_token_here":
        print("❌ [경고] .env 파일에 TELEGRAM_BOT_TOKEN이 설정되지 않았습니다!")
        print("   .env 파일을 생성하고 Telegram Bot Token을 입력해 주세요.")
        print("   (.env.example 파일을 복사하여 사용할 수 있습니다.)")
        sys.exit(1)
        
    if not GEMINI_API_KEY or GEMINI_API_KEY == "your_gemini_api_key_here":
        print("⚠️ [주의] .env 파일에 GEMINI_API_KEY가 설정되지 않았습니다.")
        print("   Gemini API Key가 없으면 LLM 응답 및 일기 생성이 작동하지 않습니다.")
        
    print(f"📁 Obsidian Vault 경로: {OBSIDIAN_VAULT_PATH}")
    print("🚀 텔레그램 Bot Polling 시작...")
    
    app = build_bot_app()
    app.run_polling()

if __name__ == "__main__":
    main()
