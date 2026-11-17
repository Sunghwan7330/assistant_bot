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
from app import llm_engine

def warn_if_llm_api_key_missing():
    """
    LLM_PROVIDER에 따라 실제로 쓰이는 키만 검사한다. 예전엔 GEMINI_API_KEY만
    체크해서, LLM_PROVIDER=claude로 돌리는 중이면(ANTHROPIC_API_KEY만 설정하고
    GEMINI_API_KEY는 비워둔 정상적인 구성이어도) 매번 오탐 경고가 떴다.
    """
    if LLM_PROVIDER == "claude_cli":
        # 키가 아니라 CLI 실행 파일이 있어야 한다. 구독 로그인 만료는 여기서 알 수
        # 없고 첫 호출의 is_error로 드러난다.
        if not llm_engine.provider.available:
            logger.warning("⚠️ [주의] LLM_PROVIDER=claude_cli인데 claude 실행 파일을 찾지 못했습니다 (CLAUDE_CLI_PATH 확인).")
    elif LLM_PROVIDER == "claude":
        if not ANTHROPIC_API_KEY or ANTHROPIC_API_KEY == "your_anthropic_api_key_here":
            logger.warning("⚠️ [주의] LLM_PROVIDER=claude인데 .env 파일에 ANTHROPIC_API_KEY가 설정되지 않았습니다.")
    else:
        if not GEMINI_API_KEY or GEMINI_API_KEY == "your_gemini_api_key_here":
            logger.warning("⚠️ [주의] .env 파일에 GEMINI_API_KEY가 설정되지 않았습니다.")

def log_llm_provider():
    """
    실제로 쓰이는 provider를 남긴다. 설정값(LLM_PROVIDER)이 아니라 만들어진 객체의
    클래스 이름을 찍는 이유: 오타 등 모르는 값은 조용히 Gemini로 떨어지므로, 설정만
    봐서는 지금 어느 쪽으로 나가는지 확신할 수 없다.
    """
    logger.info(f"🧠 LLM provider: {type(llm_engine.provider).__name__} (LLM_PROVIDER={LLM_PROVIDER})")

def main():
    logger.info("=" * 60)
    logger.info("🤖 텔레그램 LLM 능동형 개인 비서 봇 시작 중...")
    logger.info("=" * 60)

    ensure_directories()

    if not TELEGRAM_BOT_TOKEN or TELEGRAM_BOT_TOKEN == "your_telegram_bot_token_here":
        logger.error("❌ [경고] .env 파일에 TELEGRAM_BOT_TOKEN이 설정되지 않았습니다!")
        sys.exit(1)

    warn_if_llm_api_key_missing()

    log_llm_provider()
    logger.info(f"📁 Obsidian Vault 경로: {OBSIDIAN_VAULT_PATH}")
    logger.info("🚀 텔레그램 Bot Polling 시작...")

    app = build_bot_app()
    app.run_polling()

if __name__ == "__main__":
    main()
