# 🤖 텔레그램 LLM 능동형 개인 비서 봇 (Telegram Proactive Assistant Bot)

**텔레그램과 Google Gemini API**를 결합하여 사용자의 일상을 능동적으로 관찰·수집하고, 수집된 일과를 **옵시디언(Obsidian) 일기**로 자동 기록하며, 과거 일기를 **RAG(검색 증강 생성)**로 조회하는 개인 맞춤형 AI 비서 시스템입니다.

---

## 🌟 주요 특징 (Key Features)

1. **능동적 & 동적 정보 수집 (Proactive Information Gathering)**
   * 수동적인 질문/답변에 그치지 않고, 봇이 정해진 체크포인트(출근, 점심, 퇴근, 저녁)에 **먼저 연락**하여 일과 정보를 수집합니다.
   * **LLM 자율 판단 (Dynamic Context Reasoning)**: 연차, 휴가, 출장 등 사용자의 이전 답변을 고려하여 질문 내용이나 타이밍을 스스로 조율하고 꼬리 질문을 던집니다.

2. **자정 (00:00) 자동 옵시디언 일기 작성**
   * 매일 자정에 하루 동안 수집된 일과 데이터(`today_facts`) 및 대화 내역을 바탕으로 Gemini가 **옵시디언용 마크다운 Daily Note**(`Daily Notes/YYYY-MM-DD.md`)를 자동 작성해 보관소에 저장합니다.

3. **과거 기록 RAG (검색 증강 생성)**
   * 마크다운 일기가 생성되는 즉시 **ChromaDB(로컬 벡터 DB)**에 자동 인덱싱됩니다.
   * *"지난번에 갔던 강남 식당 이름이 뭐였지?"*, *"저번 연차 때 뭐 했지?"* 같은 질문 시 과거 일기를 검색해 답변합니다.

4. **자연어 스마트 알림**
   * 대화 중 *"내일 3시에 OO 미팅 알림해줘"* 처럼 말하면 LLM이 날짜와 내용을 추출하여 알림을 자동 등록하고 해당 시각에 텔레그램 메시지를 보냅니다.

---

## 🏗️ 전체 아키텍처 (Architecture)

```mermaid
flowchart TB
    subgraph UserInterface["사용자 인터페이스"]
        TG["Telegram App"]
    end

    subgraph BotCore["비서 봇 코어 (Python / FastAPI)"]
        TG_Handler["Telegram Handler\n(python-telegram-bot)"]
        Scheduler["APScheduler\n(정기 체크포인트 & 자정 작업)"]
        LLM_Engine["Gemini Engine\n(gemini-3.6-flash)"]
        DB["SQLite DB\n(chat_logs, today_facts)"]
    end

    subgraph MemoryStorage["지식 및 저장소"]
        Obsidian["Obsidian Vault\n(Daily Notes/YYYY-MM-DD.md)"]
        VectorDB["ChromaDB\n(RAG Vector Store)"]
    end

    TG <-->|"수동 대화 / 능동 메시지"| TG_Handler
    Scheduler -->|"시간별 질문 & 자정 일기 생성"| LLM_Engine
    TG_Handler <--> LLM_Engine
    LLM_Engine <--> DB
    LLM_Engine -->|"자정 일기 생성"| Obsidian
    Obsidian -->|"자동 인덱싱"| VectorDB
    VectorDB -->|"과거 메모리 검색"| LLM_Engine
```

---

## 📁 디렉토리 구조 (Directory Structure)

```
telegram_assistant_bot/
├── config.py             # 설정 파일 (체크인 시간, 경로, 환경변수)
├── database.py           # SQLite 연동 (대화 로그, today_facts, 알림 큐)
├── llm_engine.py         # Gemini API 호출, 사실 추출, 자율 추론, 일기 작성
├── obsidian_writer.py    # 옵시디언 마크다운 파일 저장 & ChromaDB RAG 연동
├── scheduler.py          # APScheduler 기반 정기 체크포인트 및 자정 일기 트리거
├── bot.py                # 텔레그램 봇 이벤트 핸들러 및 명령어 처리
├── main.py               # 메인 실행 엔트리포인트
├── .env                  # 환경 변수 (API Key, Vault 경로 등)
├── .env.example          # 환경 변수 샘플 예시
├── requirements.txt      # 파이썬 의존성 목록
└── venv/                 # 파이썬 가상환경
```

---

## 🚀 설치 및 설정 가이드 (Setup Guide)

### 1. 사전 준비 (Prerequisites)
* **Python 3.11+**
* **Telegram Bot Token** (텔레그램 [@BotFather](https://t.me/BotFather)에서 발급)
* **Google Gemini API Key** ([Google AI Studio](https://aistudio.google.com/)에서 발급)

### 2. 환경 변수 설정 (`.env`)
`telegram_assistant_bot` 디렉토리 내의 `.env` 파일을 작성합니다:

```env
# 텔레그램 봇 API 토큰
TELEGRAM_BOT_TOKEN=your_telegram_bot_token_here

# (선택) 특정 사용자 ID만 접근 허용 시 작성
ALLOWED_TELEGRAM_USER_ID=

# Google Gemini API 키
GEMINI_API_KEY=your_gemini_api_key_here

# 사용할 Gemini 모델명 (기본: gemini-3.6-flash)
GEMINI_MODEL=gemini-3.6-flash

# 옵시디언 보관소(Vault) 로컬 경로
OBSIDIAN_VAULT_PATH=/path/to/your/obsidian_vault

# SQLite DB 경로
DB_PATH=assistant.db
```

---

## 💻 실행 및 사용법 (Usage)

### 1. 비서 봇 실행
```bash
cd telegram_assistant_bot
./venv/bin/python3 main.py
```

### 2. 텔레그램 명령어
| 명령어 | 설명 |
| :--- | :--- |
| `/start` | 봇 시작 및 사용자 ID 등록 |
| `/help` | 사용 가이드 및 도움말 표시 |
| `/summary` | 오늘 현재까지 수집된 일과 수집 사실(`today_facts`) 확인 |
| `/make_daily_note` | 자정까지 기다리지 않고 수동으로 즉시 오늘 일기 옵시디언 생성 |

---

## 📝 봇 대화 및 수집 예시

* **사용자**: `"오늘 연차라서 집에서 쉬는 중"`
* **비서 봇**: `"오늘 연차를 내고 편안하게 집에서 휴식을 취하고 계시군요! 오늘 혹시 특별한 휴가 계획이나 하고 싶으셨던 일이 있으신가요?"`
* **추출된 Fact (`today_facts`)**: `[2026-08-12 연차 사용], [집에서 휴식 중]`
* **18:30 정기 질문시**: "퇴근했냐"는 질문 대신 연차 상황에 맞춰 *"오늘 휴가는 편안하게 마무리하고 계신가요?"* 로 자동 전환.
