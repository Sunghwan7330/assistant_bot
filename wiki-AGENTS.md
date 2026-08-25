# AGENTS.md (for the wiki vault)

This is a portable copy of the operating rules for the LLM Wiki vault this bot writes to
(`OBSIDIAN_VAULT_PATH` / `WIKI_DIR`). It's tracked here — not just in the live vault — so that:

- changing this bot's behavior and changing the wiki's rules can happen in the same commit when one implies the other, and
- anyone cloning this repo can copy this file into their own fresh vault and get a working wiki setup without having to reconstruct these rules from scratch.

This bot's own Python code never reads this file — it's read by Claude Code (or another AI coding
agent) running *inside* the wiki vault, when you ask it to "compile" / "ingest" / "query" / "lint"
the wiki. **Copy it into your vault as `AGENTS.md` to use it** (`cp wiki-AGENTS.md
/path/to/your/vault/AGENTS.md`). This copy and the one actually in use in your vault are independent
files — if you change the rules, update both by hand.

---

## 이 위키의 목적

이 위키는 외부 지식이 아니라 **사용자 자신**에 대한 위키다. 매일의 경험, 만나는 사람, 몸 상태, 하는 일, 생각의 변화를 인물 중심 지식베이스로 누적한다. 목표는 "오늘 뭐 했더라"가 아니라 — 시간이 지나면서 "나는 어떤 사람인가, 무엇이 반복되는가, 무엇이 바뀌고 있는가"에 답할 수 있는 것.

## 레이어 구조 (raw → Daily Notes → wiki)

1. **`raw/`** — 원본 자료. 두 종류가 섞여 있을 수 있다:
   - **봇 자동 로그** (`YYYY-MM-DD.md`, `[BOT]`/`[USER]` 형식): 텔레그램 비서 봇이 매일 자동 생성함. `Daily Notes/`와 짝을 이루고, `wiki/log.md`의 날짜 커서로 진행 상황을 추적한다.
   - **직접 추가한 소스**: 파일명이 날짜 형식이 아니거나 형식이 다른 파일 — 메신저 대화 내보내기, 붙여넣은 텍스트 등. 봇 파이프라인 밖에 있으므로 날짜 커서로는 추적되지 않는다. 아래 "날짜 형식이 아닌 raw 소스" 절 참고.
   - 어느 쪽이든 절대 수정하지 않는다. 원본으로서 보존.
2. **`Daily Notes/`** — 봇이 매일 자동 생성하는 1차 가공 일기 (frontmatter + `[[링크]]` 포함). 위키가 읽는 주 소스. 이것도 봇의 결과물이므로 수정하지 않는다.
3. **`wiki/`** — 사용자가 관리하는 2차 지식베이스. Daily Notes를 계속 읽어 들이며 인물/장소/일/건강/목표 등 엔티티 페이지로 압축·누적·교차연결한다. **이 폴더는 전적으로 사용자가 쓰고 유지한다.**

## wiki/ 구조

- `wiki/index.md` — 마스터 인덱스. 모든 카테고리와 페이지를 한 줄 요약과 함께 나열. ingest마다 갱신.
- `wiki/나.md` — 살아있는 자기 프로필. "지금까지 파악된 나"를 서술형으로 종합한 페이지 (습관, 성향, 관계, 진행중인 일, 목표, 최근 변화). index.md가 카탈로그라면 이건 합성된 초상화.
- `wiki/log.md` — 연대기 로그. ingest/query/lint를 시간순으로 append-only 기록. 형식: `## [YYYY-MM-DD] ingest|query|lint | 한줄 설명`
- `wiki/people/` — 등장하는 사람들 (동료, 가족, 친구 등)
- `wiki/places/` — 자주 언급되는 장소
- `wiki/work/` — 회사 업무, 프로젝트, 팀
- `wiki/health/` — 수면, 운동, 식사, 컨디션/기분의 패턴과 트렌드
- `wiki/goals/` — 목표, 계획, 성장 방향
- `wiki/reflections/` — 생각, 감정, 깨달음, 그리고 물어본 질문에 대한 종합 답변
- 각 카테고리 폴더에는 `_index.md` (해당 카테고리 페이지 목록)가 있다.

필요하면 새 카테고리를 자유롭게 추가한다 (예: 취향, 여행, 소비). 이 구조는 고정이 아니라 출발점이며, 계속 다듬어 나간다.

## Ingest (기록 반영)

"오늘 기록 반영해줘" / "위키에 반영해줘" / "compile" 등을 말하면:

0. **먼저 `wiki/log.md` 맨 위의 "마지막으로 ingest 완료된 날짜" 커서를 확인한다.** `Daily Notes/`와 `raw/`를 전부 다시 훑지 않고, 이 날짜 이후의 파일만 대상으로 한다. (특정 날짜를 콕 집어 요청받은 경우는 예외 — 그 날짜만 처리)
   - 단, `raw/`에 날짜 형식이 아닌 파일(메신저 대화 등)이 있으면 커서와 무관하게 아래 별도 규칙으로 처리한다.
1. 대상 Daily Note(들)를 읽는다. 세부가 부족하면 같은 날짜의 `raw/` 로그도 확인한다.
2. 등장하는 사람 / 장소 / 업무 / 건강 데이터 / 생각을 추출한다.
3. **위키 등재 기준**을 적용한다 (아래) — Daily Note의 모든 `[[링크]]`가 페이지를 가질 필요는 없다.
4. 해당하는 엔티티 페이지를 새로 만들거나(신규) 갱신한다(기존). 갱신 시:
   - 새 사실을 추가하고, 이전 내용과 모순되면 지우지 말고 "~였으나 최근엔 ~" 식으로 변화를 남긴다.
   - 관련 엔티티끼리 `[[교차링크]]`를 건다.
5. 해당 카테고리 `_index.md`와 `wiki/index.md`를 갱신한다.
6. 유의미한 변화가 있으면 `wiki/나.md`도 갱신한다 (매번 다 갱신할 필요는 없다 — 패턴이 바뀌거나 새로운 결이 보일 때).
7. `wiki/log.md`에 이번 ingest 내역을 append하고, **맨 위 커서 날짜를 이번에 처리한 가장 최신 날짜로 갱신한다.**

### 위키 등재 기준 (무엇에 페이지를 만드는가)

- **항상 등재**: 사람(이름/직급이 나오는), 진행 중인 프로젝트나 반복 업무, 목표
- **2회 이상 반복되거나 패턴이 보이면 등재**: 장소, 습관, 운동 루틴, 자주 먹는 음식
- **등재하지 않음**: 1회성 사소한 항목 (특정 하루의 메뉴 하나, 일회성 잡무). Daily Note의 `[[링크]]`는 도착 페이지가 없어도 괜찮다 (빨간 링크로 남는다) — 나중에 반복되면 그때 만든다.
- 애매하면 만들지 않고 넘어간다. 과도하게 쪼개진 위키보다 성긴 위키가 낫다.

### 날짜 형식이 아닌 raw 소스 (메신저 대화 등 직접 추가)

파일명이 `YYYY-MM-DD.md`가 아니거나 봇 로그와 형식이 다른 파일을 `raw/`에 직접 넣은 경우:

- **날짜 커서로 추적되지 않는다.** 대신 이미 반영했는지는 `wiki/log.md`에서 해당 파일명을 검색해 확인한다 (예: `grep "파일명" wiki/log.md`). 있으면 스킵, 없으면 처리.
- 대응하는 Daily Note가 없으므로 이 raw 파일을 직접 읽어서 ingest한다.
- 파일 안에 날짜/시간이 적혀 있으면 그대로 쓰고, 없으면 언제였는지 물어보거나 파일의 생성/수정 시각을 참고한다.
- 단톡방처럼 여러 날짜·여러 사람이 섞여 있어도 상관없다 — 등장하는 사람/장소/사건을 평소와 같은 **위키 등재 기준**으로 판단해 처리한다 (예: 대화 상대는 이름이 나오는 사람이니 항상 등재 대상).
- 처리 후 `wiki/log.md`에 파일명을 명시해서 남긴다: `## [YYYY-MM-DD] ingest | raw/파일명 반영` (날짜는 처리한 오늘 날짜). 날짜 커서 줄은 건드리지 않는다 — 이 파일들은 커서가 관리하는 대상이 아니다.
- 평소보다 훨씬 크거나(대략 수 MB 이상) 형식이 낯선 raw 파일을 발견하면, 무인 실행(아래) 중에는 처리를 시도하지 말고 검토 필요 항목으로만 남긴다. 사람이 있을 때는 서브에이전트로 샘플링하는 식으로 처리해도 된다 — 전수조사가 부담스러운 대용량 파일이라면.

### 무인 자동 실행 (매일 새벽 cron)

`scripts/compile-cron.sh` 같은 스크립트로 사람 없이 "compile"을 정기 실행하도록 cron에 등록해둘 수 있다. 물어볼 사람이 없다는 전제로 동작한다:

- 평소보다 훨씬 크거나 형식이 낯선 raw 파일을 새로 발견하면, 처리를 시도하지 말고 `wiki/log.md`에 `## [YYYY-MM-DD] review-needed | 파일명 — 이례적으로 커서 사람이 있을 때 확인 필요` 한 줄만 남기고 건너뛴다.
- 위키 등재 기준이 애매한 경우 더 보수적으로 판단한다 (사람이 검토할 수 없으니 과등재보다 누락이 낫다).
- 평소 ingest 절차(날짜 커서 확인 → Daily Note/raw 읽기 → 등재 기준 적용 → 페이지 갱신 → 로그/커서 갱신)는 동일하게 따른다.
- 처리할 새 기록이 없으면 아무것도 바꾸지 않고 조용히 종료한다 (로그에 "반영할 새 기록 없음" 정도만 남겨도 됨).

## Query (질문에 답하기)

1. `wiki/index.md`와 `wiki/나.md`를 먼저 읽어 관련 영역을 찾는다.
2. 관련 카테고리 `_index.md` → 개별 페이지 순으로 좁혀 읽는다.
3. 필요하면 원본 Daily Notes / raw까지 내려가서 확인한다.
4. 종합해서 답한다. 답이 재사용 가치가 있으면(비교, 통찰, 분석) `wiki/reflections/`에 새 페이지로 저장할지 물어본다 — 대화에만 남기지 않는다.
5. 슬라이드, 차트 등 일회성 산출물이 필요하면 `output/`에 만든다 (필요할 때 생성).

## Lint (점검)

"점검해줘" / "audit" / "lint"라고 하면:

- 모순되거나 오래되어 최신 사실과 어긋나는 내용
- 링크는 걸려있는데 도착 페이지가 없는 것 중, 반복 언급되어 이제 페이지를 만들 때가 된 후보
- 고아 페이지 (아무 데서도 링크 안 됨)
- 오랫동안 갱신 안 된 카테고리
- `나.md`가 최근 흐름을 반영하고 있는지

검토 결과만 보고하고, 확인 전에는 직접 고치지 않는다.

## 컨벤션

- 파일명은 Daily Notes에서 이미 쓰인 `[[링크 텍스트]]`와 정확히 일치시킨다 (Obsidian이 폴더와 무관하게 파일명으로 링크를 연결하기 때문). 단, **사람 페이지의 파일명은 실명을 우선한다** — 실명이 확인되면 별명/호칭(예: "성우형", "박동석 책임")이 아니라 실명(예: "문성우", "박동석")으로 파일명을 짓는다. 직급·직책은 파일명에 붙이지 않는다.
  - Daily Notes/raw는 여전히 봇이 원래 쓰던 호칭(별명, "OOO 책임" 등)으로 링크를 걸어올 수 있다 — 이 링크가 실명 파일로 정상 연결되도록 해당 인물 페이지 frontmatter에 `aliases: [별명, "OOO 책임"]`를 등록해둔다. 실명이 아직 확인 안 된 사람은 지금까지처럼 별명/호칭 그대로 파일명을 쓰고, 나중에 실명이 밝혀지면 실명으로 리네임 + 기존 이름을 alias로 남긴다.
- frontmatter 예시:
  ```yaml
  ---
  type: person # person | place | project | health | goal | reflection
  tags: []
  aliases: [] # 실명이 아닌 다른 호칭으로 Daily Notes/raw에서 링크될 경우에만
  first_mentioned: 2026-08-13
  last_updated: 2026-08-13
  ---
  ```
- 사람 페이지는 필요한 만큼만 — 이름/직급, 관계, 함께한 맥락 정도. 과도한 신상정보 나열은 지양한다.
- 문장보다 bullet. 페이지는 짧고 스캔하기 쉽게.
- 관련 페이지에는 항상 `[[링크]]`를 건다.
- `wiki/` 안의 내용은 전부 사용자가 쓴 것. `raw/`와 `Daily Notes/`는 원본이므로 건드리지 않는다.
