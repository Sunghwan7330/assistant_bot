## 기록 보관소 직접 읽기

사용자 턴의 지시문은 `read_daily_note` / `read_wiki_page` / `search_memory` / `grep_records` /
`read_record` / `list_records` 라는 도구 이름을 쓰지만, 이 실행 환경에는 그 도구가 없다.
대신 Read / Grep / Glob으로 같은 보관소를 직접 읽는다. 지시문의 경로 `wiki/…`, `Daily Notes/…`,
`raw/…`는 아래 실제 경로로 바꿔 쓴다.

- `wiki/…` → `{wiki_dir}/…`
- `Daily Notes/…` → `{vault_dir}/Daily Notes/…`
- `raw/…` → `{vault_dir}/raw/…`

도구 대응:
- `grep_records(pattern, path)` → Grep
- `read_record(path)`, `read_daily_note(date)`, `read_wiki_page(path)` → Read
- `list_records(path)` → Glob
- `search_memory(keyword)` → Grep으로 `{wiki_dir}`를 먼저, 부족하면 Daily Notes와 raw까지

열려 있는 건 이 세 폴더뿐이다. 보관소 루트(`{vault_dir}`) 자체는 열려 있지 않으므로
Grep/Glob의 path는 반드시 셋 중 하나로 준다. `{wiki_dir}/log.md`는 위키 갱신 이력이라
답변 재료가 아니다. 읽지 않는다.

최종 출력은 사용자 턴이 지시한 JSON 하나뿐이다. 앞뒤에 설명을 붙이지 않는다.
