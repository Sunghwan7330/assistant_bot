# 🤖 텔레그램 LLM 능동형 개인 비서 봇 (Telegram Proactive Assistant Bot)

**텔레그램과 LLM(Google Gemini 또는 Claude API 중 선택)**을 결합하여 사용자의 일상을 능동적으로 관찰·수집하고, 수집된 일과를 **옵시디언(Obsidian) 일기**로 자동 기록하는 개인 맞춤형 AI 비서 시스템입니다.

> 과거 기록의 지식화(인물/장소/일 단위로 정리·누적)는 이 봇이 쓰는 `raw/`·`Daily Notes/`를 입력으로 삼는 별도의 **LLM Wiki 파이프라인**(Claude Code 세션이 그 볼트 안에서 직접 운영, 이 봇 코드의 범위 밖)이 담당합니다. 이 봇은 그 결과물인 `wiki/`를 **읽기 전용**으로 참조해 프로필·인물/장소 정보를 대화에 활용하지만, wiki 자체를 쓰거나 갱신하지는 않습니다. 예전에 있던 ChromaDB 기반 RAG 검색은 이 방식으로 완전히 대체되었습니다. 그 파이프라인의 운영 규칙 문서(`wiki-AGENTS.md`)는 이 레포에 실제 내용으로 커밋해뒀습니다 — 봇 기능과 같은 곳에서 확인·수정할 수 있고, 이 레포를 클론한 사람도 그대로 복사해 자기 볼트에 유사한 wiki를 구성할 수 있습니다. 다만 실제 개인 기록(볼트에 쌓이는 raw/wiki 내용)은 이 레포에 전혀 들어오지 않습니다.

---

## 🌟 주요 특징 (Key Features)

1. **자연스러운 대화 & 가이드 제시 방식**
   * 취조하듯 연달아 질문하거나 불필요한 미래 일정("점심 뭐 먹을 예정이에요?")을 사전 질의하지 않습니다.
   * 기록에 유용한 추천 정보 카테고리(a, b, c)를 친절하게 가이드합니다.

2. **LLM Wiki 프로필 참조 (`app/wiki_reader.py`)**
   * 정적 템플릿(`user_profile.md`) 대신 LLM Wiki가 계속 갱신하는 살아있는 프로필(`wiki/나.md`)을 매 대화마다 그대로 읽어와 씁니다. 뻔한 정보(평일 출근 여부, 루틴 등)를 중복해서 묻지 않습니다.

3. **LLM Wiki 인물/장소/일 검색**
   * 대화 중 위키에 등재된 이름(`[[정승구]]`처럼 위키 파일명과 동일한 고유명사)이 언급되면 해당 페이지를 자동으로 찾아 대화 컨텍스트에 포함합니다. 임베딩·벡터DB 없이 파일명 매칭만으로 동작합니다.
   * 사용자가 날짜나 이름을 모른 채 물어보면("지난번에 간 그 식당 어디였지?") `search_memory` 도구가 위키 **내용**을 키워드로 훑습니다. 위키에서 한 건도 못 찾으면 Daily Note를 대신 검색합니다 — 위키는 새벽 compile 기준이라 오늘·어제 일이 아직 없기 때문입니다.

4. **프롬프트 마크다운 분리 (`app/prompts/*.md`)**
   * 페르소나, 대화 분석, 정기 체크포인트, 일기 합성 프롬프트를 완전 분리하여 코드 수정 없이 자유롭게 커스텀 및 확장할 수 있습니다.

5. **과거 날짜 소급 일기 업데이트**
   * *"어제 강남에서 홍길동 만났어"*, *"8월 10일에 제주도 갔다옴"* 같이 말하면 언어 표현에서 과거 날짜를 자동 감지하여 해당 날짜의 일기를 업데이트합니다.

6. **옵시디언 `raw/` 실시간 원본 대화록 기록**
   * 모든 텔레그램 대화 내역이 가공되지 않은 상태로 `OBSIDIAN_VAULT_PATH/raw/YYYY-MM-DD.md` 파일에 실시간 덧붙이기(Append) 저장을 지원합니다.

7. **작성된 일기 텔레그램 자동 전달**
   * 자정 (00:00) 일기 자동 생성 시 또는 `/make_daily_note` 명령어 실행 시 완성된 마크다운 일기가 텔레그램 메시지로 자동 전송됩니다.

8. **정확한 스마트 자연어 알림**
   * 타임존(`Asia/Seoul`) 및 현재 시각을 반영하여 "내일 오후 3시 미팅 알림" 요청 시 지정된 예약을 올바르게 등록 및 알림 처리합니다.

9. **일간 회전 로깅 & 텔레그램 에러 알림**
   * `logs/app.log` 파일에 하루 단위로 로그를 분할 보관하며, `NOTIFY_ERRORS_TO_TELEGRAM=true` 설정 시 주요 에러 발생 시 텔레그램으로 시스템 알림을 보냅니다.
   * long-polling 중 발생하는 일시적 네트워크 오류는 전역 에러 핸들러가 조용히 로그만 남기고(자동 재시도됨), 그 외 진짜 예외만 알림 대상으로 구분합니다.

10. **재기동에도 안전한 능동형 알림**
    * `ALLOWED_TELEGRAM_USER_ID`를 기동 시점에 바로 알림 대상으로 채워두어, 재시작 직후 사용자가 아직 메시지를 보내지 않은 상태에서도 능동형 체크인·자정 일기 전송이 스킵되지 않습니다.

11. **PID 재사용에 안전한 프로세스 관리 (`bot.sh`)**
    * `start`/`stop`/`restart`/`status`로 봇을 관리하며, PID가 죽은 프로세스의 것을 재사용한 다른 무관한 프로세스와 우연히 겹치는 경우까지 커맨드라인을 확인해 걸러냅니다.

12. **LLM 프로바이더 선택 (Gemini / Claude)**
    * `LLM_PROVIDER` 환경변수 하나로 Google Gemini와 Claude API(`app/llm_providers.py`) 사이를 전환합니다. `process_user_message`/`evaluate_proactive_checkin`/`generate_daily_note_markdown` 등 나머지 코드는 어느 쪽을 쓰는지 몰라도 되게 분리돼 있습니다.

13. **LLM Wiki 갱신 실패 감지 (`app/wiki_health.py`)**
    * 위키 갱신은 볼트의 02:00 cron이 담당하는데, 실패해도 조용히 넘어갑니다(`claude -p`가 API 오류에도 종료 코드 0을 냅니다). 매일 09:05에 ① `wiki/log.md`의 ingest 커서가 어제까지 와 있는지 ② 오늘자 compile 로그가 정상 종료됐는지를 확인해, 문제가 있으면 텔레그램으로 알립니다. 위키가 멈추면 체크인이 참고하는 일정·기념일과 과거 검색 결과가 같이 낡기 때문입니다.

14. **필요할 때만 실제로 과거 기록을 열어보는 멀티턴 tool use (`app/bot_tools.py`)**
    * "8월 15일 일기 알려줘" 같은 요청엔 `read_daily_note`/`read_wiki_page` 도구를, "지난번에 간 그 식당" 같이 날짜를 모르는 요청엔 `search_memory` 도구를 LLM이 직접 호출해서 실제 파일을 읽고 답합니다. 도구가 필요 없는 평범한 메시지는 지금까지처럼 한 번의 호출로 끝나서 속도/비용 변화가 없고, Gemini/Claude 양쪽 다 동일한 도구 스펙을 공유합니다.

---

## 📁 디렉토리 구조 (Directory Structure)

```
telegram_assistant_bot/
├── app/                      # 봇 애플리케이션 패키지 (모든 파이썬 모듈)
│   ├── __init__.py
│   ├── config.py             # 설정 파일 (체크인 시간, 경로, 환경변수)
│   ├── database.py           # SQLite 연동 (대화 로그, today_facts, 알림 큐)
│   ├── llm_engine.py         # 프롬프트 렌더링, 소급 분석 (provider는 llm_providers에 위임)
│   ├── llm_providers.py      # Gemini/Claude 프로바이더 추상화 (LLM_PROVIDER로 전환)
│   ├── bot_tools.py          # Gemini/Claude 공용 tool 스펙 + 실행 디스패처 (read_daily_note, read_wiki_page, search_memory)
│   ├── obsidian_writer.py    # 옵시디언 마크다운 일기/raw 로그 저장 + read_daily_note, search_daily_notes
│   ├── wiki_reader.py        # LLM Wiki 읽기 전용 참조 (프로필, 파일명/내용 검색, read_wiki_page)
│   ├── wiki_health.py        # LLM Wiki 갱신 실패 감지 (커서 지연 / compile 로그 오류)
│   ├── scheduler.py          # APScheduler 기반 정기 체크포인트 및 자정 일기 트리거
│   ├── bot.py                # 텔레그램 봇 이벤트 핸들러 및 에러 처리
│   ├── telegram_utils.py     # 긴 메시지 분할 전송 + 재시도 (bot/scheduler 공용 발신 경로)
│   ├── file_utils.py         # 텍스트 파일 읽기 공용 헬퍼 (못 읽으면 경고 남기고 None)
│   ├── logger.py             # 일간 회전 로깅 및 텔레그램 에러 알림 핸들러
│   └── prompts/              # 커스터마이징 가능한 프롬프트 마크다운 디렉터리
│       ├── persona.md        # 비서 페르소나 및 대화 원칙
│       ├── process_message.md# 대화 분석 및 소급 날짜 추출 프롬프트
│       ├── proactive_checkin.md # 정기 체크포인트 판단 프롬프트
│       └── daily_note.md     # 자정 마크다운 일기 합성 프롬프트
├── tests/                    # 유닛 테스트 (pytest)
│   ├── conftest.py           # 테스트용 임시 경로 격리, DB 초기화/정리 fixture
│   ├── test_bot.py
│   ├── test_bot_tools.py
│   ├── test_config.py
│   ├── test_database.py
│   ├── test_llm_engine.py
│   ├── test_llm_providers.py
│   ├── test_main.py
│   ├── test_obsidian_writer.py
│   ├── test_scheduler.py
│   ├── test_telegram_utils.py
│   ├── test_wiki_health.py
│   └── test_wiki_reader.py
├── main.py                   # 메인 실행 엔트리포인트 (app 패키지를 부팅)
├── bot.sh                    # start/stop/restart/status 실행 스크립트
├── wiki-AGENTS.md            # LLM Wiki 볼트용 운영 규칙 (범용, 실제 볼트에 복사해서 씀)
├── pytest.ini                # pytest 설정
├── .env                      # 환경 변수 (API Key, Vault 경로 등)
├── .env.example              # 환경 변수 샘플 예시
├── requirements.txt          # 파이썬 의존성 목록
├── requirements-dev.txt      # 테스트 등 개발용 의존성 (pytest, freezegun 등)
├── assistant.db              # SQLite DB (DB_PATH 기본값, 실행 디렉터리 기준)
├── logs/                     # 봇 stdout/stderr + 앱 로그
└── venv/                     # 파이썬 가상환경
```

---

## 🚀 설치 및 설정 가이드 (Setup Guide)

### 1. 환경 변수 설정 (`.env`)
`telegram_assistant_bot` 디렉토리 내의 `.env` 파일에 아래 옵션을 설정하세요:

```env
TELEGRAM_BOT_TOKEN=your_telegram_bot_token_here
ALLOWED_TELEGRAM_USER_ID=

# gemini(기본) 또는 claude
LLM_PROVIDER=gemini

GEMINI_API_KEY=your_gemini_api_key_here
GEMINI_MODEL=gemini-3.6-flash

ANTHROPIC_API_KEY=your_anthropic_api_key_here
CLAUDE_MODEL=claude-sonnet-5

OBSIDIAN_VAULT_PATH=/path/to/your/obsidian_vault
WIKI_DIR=                       # 비워두면 OBSIDIAN_VAULT_PATH/wiki 사용
DB_PATH=assistant.db
LOG_DIR=logs
NOTIFY_ERRORS_TO_TELEGRAM=true
```

> `LLM_PROVIDER=claude`로 바꾸면 `ANTHROPIC_API_KEY`만 있으면 되고 `GEMINI_API_KEY`는 없어도 됩니다(반대도 마찬가지). 프롬프트(`app/prompts/*.md`)는 두 프로바이더가 공유합니다 — Claude는 별도 구조화 출력 API 없이, 프롬프트의 "JSON으로 답하라" 지시와 기존 코드펜스 제거 로직에 그대로 의존합니다.

> `ALLOWED_TELEGRAM_USER_ID`는 접근 제한뿐 아니라 재기동 직후 능동형 알림을 보낼 대상(10번 특징)을 정하는 데도 쓰입니다. 비워두면 봇을 아무나 쓸 수 있게 되고, 재시작 후 사용자가 첫 메시지를 보내기 전까지는 능동형 알림/자정 일기 전송이 스킵됩니다. 개인용으로 쓸 거라면 본인의 텔레그램 숫자 ID로 채워두세요.
>
> `WIKI_DIR`은 LLM Wiki 프로젝트의 `wiki/` 폴더 경로입니다. 이 봇은 여기서 프로필(`나.md`)과 인물/장소 페이지를 **읽기만** 합니다 — 디렉토리가 없어도 조용히 빈 결과로 폴백하니 wiki 파이프라인을 아직 안 쓰신다면 그냥 비워두셔도 됩니다.
>
> `wiki-AGENTS.md`는 실제 볼트(`WIKI_DIR`이 가리키는 곳)에서 Claude Code가 wiki를 ingest/query/lint할 때 따르는 운영 규칙의 **범용 사본**입니다. 이 봇 코드는 이 파일을 전혀 읽지 않습니다. 새 볼트를 만드실 때 `cp wiki-AGENTS.md /path/to/your/vault/AGENTS.md`로 그대로 복사해서 시작하시면 됩니다 — 이 사본과 실제 볼트에 있는 파일은 서로 독립적이라, 운영 규칙을 바꾸면 양쪽 다 손으로 갱신해야 합니다.

### 2. LLM Wiki 주기적 compile (수동/외부 스케줄 필요)

이 봇은 `raw/`·`Daily Notes/`를 쌓기만 할 뿐, `wiki/`를 직접 갱신하지 않습니다 (읽기 전용 참조). `wiki/`가 실제로 채워지고 계속 최신 상태를 유지하려면, **주기적으로 볼트 안에서 `wiki-AGENTS.md`(또는 `AGENTS.md`)의 ingest 절차를 실행**해줘야 합니다 — 예: 매일 "compile" / "위키에 반영해줘"라고 요청.

- 이 작업은 의도적으로 봇 코드에 통합돼 있지 않습니다. 어떤 AI 코딩 에이전트(Claude Code, Codex, Cursor 등)를 쓸지는 사람마다 다르므로, 특정 CLI를 봇의 하드 디펜던시로 만들지 않기 위함입니다.
- 직접 대화창에서 그때그때 요청해도 되고, 시스템 cron 등으로 주기 실행하도록 자동화해도 됩니다 (예: `claude -p "compile" --allowedTools "Read Write Edit Grep Glob Bash" --output-format text`를 볼트 디렉터리에서 실행).
- 오래 방치하면 `wiki/log.md`의 날짜 커서가 밀려서 반영할 raw/Daily Notes가 계속 쌓이기만 하고, 봇의 `search_wiki()`/`get_wiki_profile()`이 참조하는 내용도 오래된 상태로 남습니다.

### 3. 비서 봇 실행
```bash
cd telegram_assistant_bot
./bot.sh start     # 백그라운드 기동 (PID: .bot.pid, 로그: logs/bot.out)
./bot.sh stop       # 정상 종료 (SIGTERM → 10초 대기 → 필요시 SIGKILL)
./bot.sh restart
./bot.sh status
```
가상환경 경로가 `venv/bin/python`이 아니면 `PYTHON_BIN` 환경변수로 지정할 수 있습니다: `PYTHON_BIN=/path/to/python ./bot.sh start`

---

## 🧪 테스트

```bash
cd telegram_assistant_bot
./venv/bin/python -m pip install -r requirements-dev.txt   # 최초 1회
./venv/bin/python -m pytest
```

`tests/conftest.py`가 `OBSIDIAN_VAULT_PATH`/`DB_PATH`/`LOG_DIR`을 임시 디렉토리로 격리하므로, 테스트를 돌려도 실제 옵시디언 볼트나 운영 DB는 건드리지 않습니다.

---

## 💻 텔레그램 명령어
| 명령어 | 설명 |
| :--- | :--- |
| `/start` | 봇 시작 및 사용자 ID 등록 |
| `/help` | 사용 가이드 및 도움말 표시 |
| `/summary` | 오늘 현재까지 수집된 일과 수집 사실(`today_facts`) 확인 |
| `/make_daily_note` | 즉시 오늘 일기를 합성하여 옵시디언 저장 및 텔레그램 전송 |
| `/reminders` | 예약된 알림 목록 (번호 · 시각 · 내용) |
| `/cancel_reminder <번호>` | 예약된 알림 취소 (행은 지우지 않고 `cancelled_at`만 기록) |

등록되지 않은 명령어를 보내면 위 목록을 안내합니다.

### 텍스트가 아닌 메시지
아직 글만 읽습니다. 사진·음성·파일 등에 **캡션**이 달려 있으면 그 캡션은 일반 메시지와 똑같이
처리되어 기록되고, 캡션이 없으면 읽지 못한다는 안내만 보냅니다(이 경우 아무것도 기록하지 않습니다 —
내용 없는 자리표시자가 `raw/`를 거쳐 위키에 그날의 일과로 적히는 것을 막기 위함).
