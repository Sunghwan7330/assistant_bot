# AGENTS.md

This file provides guidance to AI coding agents (Claude Code, Codex, Cursor, etc.) when working with code in this repository.

## Commands

```bash
# Run the bot (background, PID-file managed)
./bot.sh start | stop | restart | status
PYTHON_BIN=/other/venv/bin/python ./bot.sh start   # if venv isn't at ./venv

# Install deps — venv/bin/pip has a broken shebang (baked-in stale path), always go through -m
venv/bin/python -m pip install -r requirements.txt
venv/bin/python -m pip install -r requirements-dev.txt   # adds pytest, pytest-asyncio, freezegun

# Tests
venv/bin/python -m pytest                                    # all
venv/bin/python -m pytest tests/test_database.py             # one file
venv/bin/python -m pytest tests/test_database.py::test_reminder_lifecycle   # one test

# Logs
tail -f logs/bot.out     # stdout/stderr of the process bot.sh manages
tail -f logs/app.log     # the app's own daily-rotating logger (app/logger.py)

# Replay past messages to compare providers/prompt versions (see "Replay eval" below)
venv/bin/python scripts/replay_eval.py run --provider gemini --name gemini-v7 --jobs 1
venv/bin/python scripts/replay_eval.py judge gemini-v7      # scored against eval_runs/reference
venv/bin/python scripts/replay_eval.py report reference gemini-v7   # → eval_runs/report.md
```

## Architecture

A single-user Telegram bot (long-polling, `python-telegram-bot`) that acts as a proactive personal
assistant: it chats naturally, silently extracts "facts" from the conversation, accumulates them
per day, and at midnight synthesizes the day into a full Obsidian daily note that gets written to
disk *and* sent back to the user on Telegram.

All Python modules live in the `app/` package (imports between them are absolute — `from app.config
import ...`); `main.py` at the repo root is the only entrypoint and just boots `app.bot.build_bot_app()`,
which is what `bot.sh` runs and what its PID-identity check greps for. Prompts moved with the code to
`app/prompts/`, so `config.PROMPTS_DIR` is package-relative, while `.env` stays at the repo root and
`config.PROJECT_ROOT` (`Path(__file__).resolve().parent.parent`) is what points at it — anything else
that needs a repo-root-relative path should use that constant rather than walking up from `__file__`
again. A *relative* `DB_PATH`/`LOG_DIR` (the defaults, and what `.env` uses) is resolved against
`PROJECT_ROOT` by `config._root_relative`, **not** against the cwd. It used to be cwd-relative, and
the crontab entry `*/10 * * * * .../bot.sh start` runs from `$HOME`: when the bot died on
2026-10-17 cron restarted it there, and it silently started a fresh `~/assistant.db` and `~/logs/`
while two months of history stayed in the repo's `assistant.db` — split for six weeks until
2026-12-01, when the two were merged back (no overlapping rows: repo ≤ 10-17 09:27, home ≥ 10-17
12:30). Don't reintroduce a cwd-relative path anywhere.

Message flow (`app/bot.py:handle_message`):
1. Every incoming message is saved verbatim to two places: the `chat_logs` SQLite table and
   `OBSIDIAN_VAULT_PATH/raw/YYYY-MM-DD.md` (append-only, never rewritten).
2. `llm_engine.process_user_message()` sends persona + wiki profile + recent history + today's
   already-extracted facts + any matched wiki pages to the active LLM provider and gets back JSON:
   `response_text`, `target_date`, `extracted_facts`, `reminder_intent`.
3. `extracted_facts` are stored in the `today_facts` table keyed by `target_date` — **not always
   today**. If the user says "어제 XX 했어" the LLM resolves `target_date` to that past date, and
   the handler regenerates + overwrites that past day's Obsidian note on the spot (retroactive
   diary edits).
4. `app/scheduler.py` (APScheduler, runs in-process on the same asyncio loop) drives everything
   time-based: 4x/day proactive check-in evaluation (`evaluate_proactive_checkin` decides *whether*
   to speak, not just what), a 00:00 job that synthesizes + saves + sends the finished daily note,
   a daily 09:05 wiki-health check (`wiki_health.check_wiki_health`, see below), and a 1-minute
   reminder-queue poll.
5. All three LLM call sites — `process_user_message()`, `evaluate_proactive_checkin()`, and
   `generate_daily_note_markdown()` (does the real daily-note synthesis per `app/prompts/daily_note.md`:
   YAML frontmatter, time-of-day sections, `[[wikilinks]]`) — are `async def` and retry on a
   transient provider failure (Gemini `503` etc.) before falling back: `process_user_message` 1
   retry after 3s (it's on the path a user is actively waiting on a reply for, so the backoff stays
   short), the other two 5s/15s (2 retries, 3 attempts total) since nothing is blocked on them in
   real time — `evaluate_proactive_checkin` returns `failed: True` on total failure so the scheduler
   can retry it once (see the check-in bullet below), `generate_daily_note_markdown` falls back to a bare fact list (added after two
   consecutive midnight runs hit Gemini `503` and silently produced degraded notes). In all three,
   the retry wait is `await asyncio.sleep(...)` and the (synchronous) provider call itself runs via
   `asyncio.to_thread(...)`, so neither the normal call nor a multi-attempt retry blocks the bot's
   single asyncio event loop — a plain `time.sleep()` here used to stall message handling and other
   scheduler jobs for up to 20s. Their call sites (`app/bot.py` x2, `app/scheduler.py` x2) are already inside
   `async def` functions, so they just `await` them.
6. `obsidian_writer.save_daily_note_if_not_downgrade()` writes `Vault/Daily Notes/YYYY-MM-DD.md`
   — overwriting, except when a fallback would replace an existing note (see below).

Things a fresh read of the individual files won't make obvious:

- **`telegram_utils.send_long_message(send_fn, text, parse_mode)` is the one place that knows how
  to deliver a long Telegram message safely**, shared by `app/bot.py`'s `reply_safely` (wraps
  `Message.reply_text`) and `app/scheduler.py`'s `_send_to_user` (wraps `Bot.send_message`, and is in
  turn the single outbound path for all four scheduler jobs) — those two call shapes differ, so the
  shared function takes a `send_fn(chunk, parse_mode)` callback instead of a `telegram` object
  directly. It splits text over 4000 chars into multiple messages
  (never truncates), retries once as plain text on `BadRequest` (Markdown parse failure), and retries
  up to twice more on `NetworkError`/`TimedOut` with a short delay. Before this existed, `app/bot.py`'s
  `make_daily_note_command` and `app/scheduler.py`'s midnight job each had their own hand-rolled
  `text[:3900] + "..."` truncation with none of these protections — a long daily note's tail could
  silently vanish, and a network blip during either send had no retry. The midnight job intentionally
  still passes `parse_mode=None` (plain text) — LLM-generated markdown sent unescaped through
  Telegram's Markdown parser risks `BadRequest`, so that call site stays formatting-free on purpose;
  don't "fix" it to `Markdown` without checking with the user first.
- **Three pieces of boilerplate now live in exactly one place each; prefer them over re-rolling.**
  (1) `llm_engine._with_retries(label, delays, call)` runs the retry loop for all three LLM call
  sites — it retries, logs `[<label>] (재시도 n/m, x초 후)`, sleeps via `asyncio.sleep`, and re-raises
  the last error so each caller picks its own fallback (that's why the "gave up" log line stays at
  the call site: the daily note's wording mentions the fallback, the others don't). Delays come from
  `USER_FACING_RETRY_DELAYS` / `BACKGROUND_RETRY_DELAYS`, and the per-error wait is still decided by
  `_retry_delay_for` (0 for `LLMJsonError`). (2) `database._cursor(commit=False)` is a context
  manager doing connect → cursor → optional commit → guaranteed close; every query in that module
  goes through it, so no function re-opens a connection or has to remember `close()` on an early
  return. (3) `file_utils.read_text_file(path, label)` is the "read a file we don't own, warn and
  return None if we can't" helper shared by `wiki_reader`, `obsidian_writer` and `wiki_health` —
  callers just skip on `None`. `label` is the log prefix (`[Wiki]`, `[Daily Note]`, `[Wiki Health]`).
- **Every Daily Notes path goes through `obsidian_writer.daily_note_path(date_str)`**, and that's
  where the `YYYY-MM-DD` validation lives. `save_daily_note`/`read_daily_note`/
  `save_daily_note_if_not_downgrade` all call it, so a bad LLM-supplied `target_date` can't put a
  file outside `Daily Notes/` — a new function that builds the path by hand would lose that.
- **Scheduler jobs send first and record second, and that order is load-bearing.** The proactive
  check-in and the reminder queue used to do `save_chat_message` → `save_raw_chat_log` →
  `bot.send_message`. `raw/` is the wiki compile's *input*, so a failed send left a bot utterance the
  user never saw sitting in `raw/YYYY-MM-DD.md`, and the next 02:00 compile ingested it as that day's
  diary content. Worse for reminders: `mark_reminder_sent` came *after* the send too, so a failed
  send left `is_sent = 0` and the whole thing repeated a minute later — a 30-minute Telegram outage
  appended the same line to `raw/` 30 times. Now every job `await`s `_send_to_user` first and only
  records once it returns; `send_long_message` raises when its retries are exhausted, and that
  exception is what keeps the writes from happening. `check_pending_reminders_job` additionally wraps
  **each** reminder in its own `try`/`except` (one shared `try` around the `for` meant a failure on
  the first reminder skipped every other reminder due at the same minute) and orders the writes
  send → `mark_reminder_sent` → logs, so the narrowest remaining failure window can only cause one
  duplicate send, never a silent drop. A failed reminder is simply left `is_sent = 0` and retried on
  the next minute's poll — no separate retry bookkeeping. Reminder text is plain (`⏰ [알림] ...`, no
  `**`) because `_send_to_user` sends it with `parse_mode=None`; the old `**[알림]**` literally
  rendered the asterisks.
- **`app/bot.py`'s `guarded(label)` decorator wraps every command/message handler** so the
  "check `is_user_allowed` → run the handler → on any exception report it" shell exists in
  exactly one place instead of being copy-pasted into all five handlers. `label` is the exact prefix
  `notify_error` used to hardcode per handler (e.g. `"Handle message error"`) — kept as-is so log
  greps don't break. A new handler needs `@guarded("...")` and nothing else to get the same auth
  check and error handling as the rest.
- **Every update kind now lands on exactly one handler, and the registration order in
  `build_bot_app` is what makes that true.** For a long time the only message handler was
  `filters.TEXT & ~filters.COMMAND`, so photos, voice notes, stickers, files and mistyped commands
  matched nothing and vanished with no reply and no record — indistinguishable from a dead bot. Three
  handlers now follow the named `CommandHandler`s, **in this order**: text, then
  `filters.COMMAND` → `unknown_command`, then `~COMMAND & ~TEXT & ~StatusUpdate.ALL` →
  `handle_non_text_message`. PTB runs only the first matching handler in a group, so putting the
  `filters.COMMAND` catch-all before the real commands would turn `/help` into "unknown command";
  `tests/test_bot.py` pins both the order and the filter routing (with real `telegram.Message`
  objects, since that filter expression over- and under-matches in ways that fail silently).
  `handle_non_text_message` routes a **caption** through `process_text_message` — the same path a
  plain text message takes, since a caption is the user's own sentence, and a photo of lunch captioned
  "오늘 점심 탕볶밥" used to be thrown away whole. The caption is passed through verbatim with no
  `[사진]`-style tag, and an attachment with *no* caption is answered but **not** recorded: a
  placeholder like "사진 1장 받음" would reach `raw/` and the next compile would write it into the
  wiki as that day's activity. That's also why `handle_message` is now a two-line wrapper around
  `process_text_message(update, text)`.
- **`get_due_reminders` compares times as *strings*, which is why `add_reminder` validates.**
  `WHERE target_time <= ?` on TEXT means a value that isn't `YYYY-MM-DD HH:MM:SS` doesn't fail — it
  just sorts wrong. `"내일 15시"` is greater than every ASCII date string, so such a reminder would
  **never** fire, while the user had already been told "예약되었습니다". `database.normalize_reminder_time`
  now parses and reformats (accepting the `T` separator and an omitted `:SS`) and raises `ValueError`
  otherwise; `process_text_message` catches that and says the reminder was *not* scheduled.
  `app/prompts/process_message.md` tells the model to emit `null` and ask when it can't pin the time down.
  A time in the *past* is deliberately still accepted — it fires on the next 1-minute poll, which is
  visible and correctable, unlike vanishing.
- **Cancelling a reminder sets `cancelled_at`; it does not delete the row, and it is not `is_sent`.**
  "sent" and "cancelled" are different facts and collapsing them into one column loses the
  distinction forever, so `cancelled_at TEXT` is a separate column — added to the `reminders` table by
  an idempotent `PRAGMA table_info` check in `init_db`, since the production DB predates it (verified
  against a copy of the live DB: column added, rows intact, second run clean). Every reminder query
  (`get_due_reminders`, `get_pending_reminders`) must therefore filter `cancelled_at IS NULL` — a new
  one that forgets will resurrect cancelled reminders. `cancel_reminder` returns the row it cancelled
  so `/cancel_reminder` can echo it back; a wrong number is how the user finds out they cancelled the
  wrong thing.
- **A failed daily-note synthesis must never overwrite an existing note. This destroyed a real
  note.** `generate_daily_note_markdown` returns a bare `# 날짜 / ## 수집된 정보 / - fact` list when
  its 3 attempts are exhausted. For the midnight job's first write that beats nothing, but the same
  function feeds two paths that write over notes that already exist: the retroactive update in
  `process_text_message` (user mentions a past day → that day's note is regenerated) and
  `/make_daily_note` (run twice in a day). On **2026-08-24 20:30** the user added a fact about 08-23,
  the regeneration hit `429` three times, and the fallback overwrote the note the midnight job had
  properly synthesized 20 hours earlier — 1,999 bytes of frontmatter, time-of-day sections and
  `[[wikilinks]]` replaced by a 455-byte bullet list. It sat that way for 20 days and the wiki
  ingested the degraded version. So `generate_daily_note_markdown` now returns
  `obsidian_writer.DailyNote(markdown, is_fallback)` instead of a plain `str`, and **every** call site
  saves through `save_daily_note_if_not_downgrade`, which refuses to write fallback content over an
  existing file (and says so to the user — the facts stay in the DB, so a later regeneration picks
  them up). `DailyNote` lives in `obsidian_writer` because `llm_engine → bot_tools → obsidian_writer`
  already exists and the reverse import would be a cycle. The rule keys on `is_fallback` alone,
  never on heuristics like "the new text is shorter" — a genuine synthesis is often shorter than the
  previous day's, and a length rule would make saving unpredictable. `save_daily_note` still exists
  as the unconditional primitive; don't call it directly from a path that can overwrite.
- **Telling the operator and telling the user are two different paths, and only one of them is
  switchable.** `logger.notify_error` is the *operator* path: it always logs, and reaches Telegram
  only when `NOTIFY_ERRORS_TO_TELEGRAM` is on — which it is not by default, and the key wasn't even
  in `.env.example`. For a long time that was the only thing a failed handler did, so a failure meant
  the user sent a message and got **nothing back, with no way to tell** (2026-09-04 20:26
  `Handle message error: httpx.ConnectError`). So `guarded` now also calls `bot.apologize_safely`,
  which is *not* gated by the switch: one plain-Korean sentence (`bot.USER_FACING_ERROR`) to whoever
  is waiting. `scheduler.run_midnight_daily_note_job` has the same split via
  `scheduler._notify_user_safely` — the daily note is the bot's actual product, so its failure names
  the date and points at `/make_daily_note`. Both "safely" helpers swallow their own send failures on
  purpose: they run from inside an `except`, the original failure is often *itself* a send failure,
  and an exception escaping there would climb past the handler's own error handling. Keep the switch
  defaulted off — turning it on adds raw exception text including self-recovering noise.
- **Polling `Conflict` is logged and deliberately not reported to the user.** `Conflict: terminated
  by other getUpdates request` fired 5 times between 2026-08-27 and 2026-09-12 and the bot survived
  every one (e.g. 09-12 08:00 conflict → 10:54 facts extracted normally); Telegram is just still
  holding a previous long-poll. There is nothing the user can do, so `global_error_handler` treats it
  like the `NetworkError`/`TimedOut` case: `logger.warning` and return. Don't add a singleton lock on
  the strength of these log lines alone — check for an actual second process first.

- **The LLM provider is swappable, and `app/llm_engine.py` doesn't know which one is active.**
  `llm_providers.get_provider()` picks `GeminiProvider`, `ClaudeProvider` or `ClaudeCliProvider`
  based on `LLM_PROVIDER` (`"gemini"` default, `"claude"` = Anthropic API, `"claude_cli"` = local
  `claude -p` on the subscription login — see the next bullet) and is called once at `llm_engine` import time
  into the module-level `provider`. Both classes expose the same interface — `.available` (bool),
  `.generate_text(prompt, json_mode=False) -> str`, and `.generate_with_tools(prompt, tools,
  tool_executor, max_rounds=3) -> str` — so every LLM call site in `app/llm_engine.py` is
  provider-agnostic. Claude has no equivalent to Gemini's `response_mime_type="application/json"`
  enforced-JSON mode; neither method uses forced JSON on either provider (`generate_with_tools`
  can't combine tools with Gemini's forced-JSON mime type at all) — both rely on the prompt's own
  "respond with JSON" instruction plus `clean_json_text()`'s code-fence stripping. Adding a third
  provider means adding one more class with that interface and one more branch in `get_provider()`
  — nothing else changes.
- **`ClaudeCliProvider` (`LLM_PROVIDER=claude_cli`) runs `claude -p` as a plain model backend —
  no skills, no CLAUDE.md, no user settings.** The prompt is the same one `llm_engine` builds for
  every provider, sent on **stdin** (passing it as an argument with stdin left open makes the CLI
  wait 3s for input — measured). User/project settings, MCP discovery and session persistence are
  all off and the CLI runs in an empty fixed workdir under the system temp dir, because run from the
  repo it would load this AGENTS.md into the bot's context. Four things are load-bearing:
  (1) **`ANTHROPIC_API_KEY` is stripped from the child env** — the bot has it from `.env`, and with
  it set the CLI authenticates with the API key instead of the subscription (that key had zero
  credit when this was built, so every call would 400). `--bare` can't be used for the same reason:
  it reads only `ANTHROPIC_API_KEY`, never OAuth. (2) **Success is decided by the JSON result's
  `is_error`/`subtype`, never the exit code** — `claude -p` exits 0 on API errors like the 429
  "session limit" that killed the 2026-09-12 wiki compile, with the error sentence in `result`.
  Taken as text, that sentence would come back from `generate_daily_note_markdown` as a non-fallback
  note and overwrite a real one; `_parse_cli_result` raises `ClaudeCliError` instead so
  `_with_retries` and the existing fallbacks work unchanged. (3) **Tools go through
  `app/mcp_tool_server.py`, a hand-rolled stdio MCP server** (no `mcp` dependency — it only needs
  `initialize`/`tools/list`/`tools/call`/`ping`) that serves `bot_tools.TOOL_SPECS` via
  `execute_tool`, so the wiki-first search, path validation and `[Tool]` log lines are exactly the
  same as with the API providers; the CLI gets `--tools ""` (no built-in Bash/Read/Edit at all) and
  an `--allowedTools` list of only the passed tool names. The `tool_executor` argument is therefore
  accepted but not called — execution happens in the server process. `--max-turns` (hidden flag,
  but works) enforces `max_rounds`; unlike the API providers, exceeding it is an error
  (`error_max_turns`), not "return the last text". (4) **The MCP server is a second process writing
  the same `app.log`, so it swaps the `TimedRotatingFileHandler` for a plain `FileHandler`.** A
  rotating handler in a short-lived process that writes first after midnight rotates `app.log` to
  `app.log.<yesterday>`, and the bot's own rotation then deletes that name as "already exists" — a
  whole day of log gone. Only the long-lived bot process rotates. (It also gets the bot's resolved
  `OBSIDIAN_VAULT_PATH`/`WIKI_DIR`/`LOG_DIR` via env so it reads exactly what the bot reads.) Under
  cron, `claude` is not on `PATH`; `_resolve_cli_path` falls back to `~/.local/bin/claude`. Measured 2026-12-01: ~1.3s CLI startup overhead, ~4.3s for
  a real 14k-token `process_message` prompt on Sonnet, ~6–7s with one tool round-trip. All usage
  counts against the same subscription limit as the 02:00 wiki compile and interactive Claude Code.
- **By default (`CLAUDE_CLI_TOOLS=builtin`) the CLI's conversation replies don't use the MCP
  server at all — the CLI reads the vault itself with built-in `Read`/`Grep`/`Glob`.** Points (3)
  and (4) above apply only to `CLAUDE_CLI_TOOLS=mcp`, which is kept as the fast mode and the way
  back. Why the switch: replaying real messages against a vault snapshot taken at each message's
  arrival time (2026-12-02), the three narrow tools answered "요즘 운동 얼마나 했더라?" with
  "last workout early September", while builtin read `wiki/health/운동.md` and got the real
  11/26 squat session. It costs ~15–30s per reply instead of ~10s, which the user accepted
  explicitly in exchange for quality. What keeps this safe and provider-neutral:
  - **The prompt is unchanged.** `process_message.md` still names `bot_tools`' tool names and
    `wiki/…`-style paths; `app/prompts/cli_vault_guide.md`, appended to the system prompt, maps each
    tool to `Read`/`Grep`/`Glob` and each path prefix to the real directory. That's why `llm_engine` still
    doesn't know which provider or mode is active. The facts-only-from-the-user-message rule holds
    for anything read this way too.
  - **Read-only, and confined to `wiki/`, `Daily Notes/`, `raw/`.** The tools are only
    `Read,Grep,Glob`; saving still happens in the bot from the returned JSON, so every overwrite
    guard and validation above still applies. `--restricted` confines file tools to the working
    dir plus `--add-dir`, and `--permission-prompts none` denies anything that would ask. Measured:
    the repo's `.env`, the vault's own `AGENTS.md`, and `imports/` (KakaoTalk originals) were all
    refused. The vault root is deliberately **not** an `--add-dir`, for exactly those last two.
    Never put `Read` in `--allowedTools`, because that allows it on any path.
  - **`--output-format stream-json`** so `_log_cli_tool_uses` can write a `[CLI Tool]` line per
    call (and a warning per refused one) — the replacement for the `[Tool]` log, and the only way
    to see what the model looked at. The final stream line is the same result object, so
    `_parse_cli_result` is shared. `--max-turns` is `_CLI_BUILTIN_MAX_TURNS` (15), not the
    `max_rounds=3` sized for the MCP tools; effort is `medium`.
  - The model occasionally probes `Read /dev/null` and gets refused; it's harmless noise.
- **`process_user_message` uses real multi-turn tool use, not just injected context.** `app/bot_tools.py`
  declares three tools (`read_daily_note(date)`, `read_wiki_page(path)`, `search_memory(keyword)`) in
  one provider-neutral JSON Schema-ish spec (`TOOL_SPECS`) that both providers translate to their own
  tool-call format, and one dispatcher (`execute_tool`) that both call back into. When the model
  doesn't need to look anything up (the common case — logging today's events), it answers in a single
  turn, same cost as before; when it does (e.g. "8월 15일 일기 알려줘"), `generate_with_tools` loops
  (bounded by `max_rounds`, default 3) calling `execute_tool` and feeding the result back until the
  model returns final text. `execute_tool` never raises — a failure becomes a text result the model
  can react to (e.g. "그 날짜엔 기록이 없습니다"), because a raised exception would break the loop with
  no way to recover. `execute_tool` is a thin logging wrapper over `_dispatch`, and that log line is
  the **only** way to see tool use at all: whether the model calls a tool is decided inside the
  prompt, so with no logging there was no way to tell if the three tools were ever used in
  production, let alone whether a change to their `TOOL_SPECS` descriptions helped. Results are
  truncated to `_RESULT_PREVIEW_CHARS` in the log — a wiki page or daily note printed in full would
  bury `app.log` under diary content. The file access itself lives in `app/obsidian_writer.py`/`app/wiki_reader.py` next to the
  other file-access functions, not in `app/bot_tools.py` — that file only holds the schema and the
  dispatch (plus `_search_memory`, the one piece of logic that genuinely spans both modules; see the
  next bullet). The two path-taking tools reject path-traversal-ish input (`read_daily_note` via a
  strict `YYYY-MM-DD` regex, `read_wiki_page` via `os.path.realpath` + a `WIKI_DIR`-prefix check)
  since the arguments are LLM-supplied; `search_memory` takes a keyword, so it has no path to abuse.
  **The exact Gemini function-calling response shape does not match the SDK's own
  published README example** (confirmed by hitting both live): `response.function_calls[0]` is
  already the `FunctionCall` object (`.name`/`.args` directly, not nested under `.function_call`),
  and the function-response turn must use `Content(role="user", ...)` — `role="tool"` from the docs
  is rejected with a 400. Don't "fix" these back to match the docs without testing against the real
  API first.
- **`search_memory(keyword)` is wiki-first with a Daily-Notes fallback, and the fallback decision is
  made in code, not by the model.** `bot_tools._search_memory` calls `wiki_reader.search_wiki_content`
  first and falls back to `obsidian_writer.search_daily_notes` only when the wiki returns **zero**
  hits; results are labelled `[위키]`/`[일기]` so the model knows which it got. Deciding in code — vs.
  handing the model two separate search tools and telling it "wiki first, notes if that's not enough"
  — costs no extra tool round (which matters against `max_rounds=3`) and makes the same question take
  the same path every time, so it's testable. The mechanical "zero hits" rule is enough because the
  situation that actually needs the fallback *is* the zero-hit one: the wiki is only rebuilt by that
  other project's 02:00 cron, so today's and often yesterday's events simply aren't in it yet. The
  other case — the wiki hit something but the model wants more detail — needs no fallback, since wiki
  hits carry dates (`8/26 탕볶밥으로 점심`) and the model can just call `read_daily_note` next.
- **Besides those three, `bot_tools` has `grep_records` / `read_record` / `list_records`, and every
  provider is told to look things up before answering.** They are the provider-neutral equivalent of
  the CLI's `Grep`/`Read`/`Glob` (`app/record_reader.py`), over the same three folders the builtin
  CLI mode gets — `wiki/`, `Daily Notes/`, `raw/` — with paths written vault-relative
  (`wiki/people/x.md`). `record_reader.resolve` realpaths every LLM-supplied path and refuses
  anything outside those folders (vault root, its `AGENTS.md`, `imports/`) and `wiki/log.md`. The
  "찾아보기" guidance lives in `process_message.md` (not in a provider-specific file), and the prompt
  ends with a final checklist — placed last because a weak model obeys the end of a 33KB prompt far
  more than its middle. Two code-level pieces exist because prompts alone weren't enough:
  - **`require_tool`**: `llm_engine.needs_lookup` (≥ `LOOKUP_MIN_CHARS` = 15 chars) makes
    `generate_with_tools` force a tool call on the **first round only** — Gemini `mode="ANY"`,
    Claude API `tool_choice: any`; the CLI accepts and ignores it (Sonnet looks things up on its
    own). Measured 2026-12-03: with identical prompts Flash-Lite looked things up in 11/15 replayed
    messages on one run and 3/15 on the next; forced, 15/15 and the best scores of any version.
  - **Gemini's last round**: when `max_rounds` (now `PROCESS_MESSAGE_MAX_ROUNDS` = 6) runs out
    mid-search, one more call is made with tools set to `NONE` *and* an instruction text appended
    to the last tool-result turn. Tools-off alone returned an empty string (measured), which then
    failed JSON parsing and restarted the whole search.
  `read_wiki_page` also strips a leading `wiki/`, because the model copies paths from
  `grep_records` results and failed the same page three times in a row without it.
  The JSON reply also carries **`record_notes`** (written before `response_text`): the 1–3
  concrete facts, with sources, that the answer will use. Nothing reads it — the bot ignores the
  key, and it is never stored as a fact — it exists because making Flash-Lite write its evidence
  down first cut judged factual errors from 5–6 to 1–2 per 15 replays (invented "지난주부터 챙겨온
  습관"-style backstory mostly disappeared). Forcing a tool call on the first **two** rounds was
  tried (v10, 2026-12-03) and made things worse — more lookups, more misread records (8 errors) —
  so `require_tool` stays first-round only; "look up each person/topic separately" in the prompt
  is what raised memory use instead. `grep_records` keeps each file's **last** 12 matching lines
  (wiki pages are append-ordered, so the tail is the recent end); cutting from the front hid the
  11/26 workout behind 40 older lines.
- **Replay eval (`scripts/replay_eval.py`) is how prompt/provider changes get judged, not vibes.**
  `run` replays `scripts/replay_cases.json` (15 real past messages + 1 synthetic) through the
  production prompt builder (`llm_engine.build_process_message_prompt`, extracted for this) against
  a per-run snapshot as of each message's arrival: a DB copy cut at that chat_log id, Daily Notes
  before that date, raw cut at that line. The wiki can't be rolled back (the vault has no history),
  so it leaks later facts — cases where that matters are marked ⚠, and one (머도쿠 progress,
  answered from the future) was dropped. `eval_runs/reference` is CLI-builtin output; `judge` has
  Sonnet (CLI builtin, inside the same snapshot, so it can check claims against the records instead
  of calling everything unmentioned "invented") score memory/usefulness/tone and list errors. The
  reference is a target, not ground truth. Judging is the expensive part (~20–30s per case on the
  subscription; it exhausted the 5-hour limit once), and `judge` resumes only failed cases.
  `eval_runs/` holds copies of the diary and chats and is gitignored — never commit it. Gemini is on
  the free tier (15 req/min per model), so run with `--jobs 1`; the child already waits 20/40/60s
  on 429.
- **Three things in `search_wiki_content` look like bugs but are deliberate.** (1) It uses its own
  exclusion set (`_CONTENT_SEARCH_EXCLUDED`), *not* `search_wiki`'s `_EXCLUDED_FILENAMES`, and the
  two are near-opposites on purpose — `_index.md`/`index.md` are useless for filename matching but are
  the single most valuable files for content search (`places/_index.md` alone summarises every place
  with dates, menus and companions), while `log.md` (ingest chronicle, a third of the wiki, matches
  almost every keyword) and `나.md` (already injected verbatim into every prompt as `wiki_profile`)
  are pure noise here. (2) It matches the **filename as well as** the body, even though every real
  wiki page currently opens with `# <title>` and would be found by body matching anyway — that
  convention belongs to the other project, not this one, so don't lean on it. (3) For a very long
  matched line it returns windows around the **last** occurrences, not the first: the only lines that
  long are append-ordered chronicles (`index.md`'s 현황 is a single ~5,000-char line), so the tail is
  the recent end — searching `드라마` used to surface only "9/7 시청 중(6화)" while the 9/9 완결 sat
  further along the same line.
- **The check-in times in `CHECKIN_SCHEDULES` were fitted to when the user actually replies, not
  to when it seems polite to ask**, and `llm_engine._missing_coverage` is what keeps a check-in from
  being generic filler. Measured over 2026-08~09: replies within 60 min were 18/25 (morning) and
  17/28 (lunch) but only 9/23 for the old 18:30 evening slot, whose median reply lag was 93 minutes —
  evening content actually arrived 20:00–22:00, so that slot moved to 20:30. The 22:30 slot carries
  the topic string `"하루 마무리 회고"`, which `app/prompts/proactive_checkin.md` branches on to allow
  exactly one reflective question (the rest of the persona forbids questions); changing that string
  silently turns the branch off. `_missing_coverage(today_facts, now)` names the day's still-empty
  topics into `{missing_topics}` so the model picks one to mention instead of repeating a generic
  invitation — each entry is gated on an hour, because saying "no dinner logged" at 09:00 is both
  obvious and the forbidden "asking about a future plan". The keywords are matched as plain
  substrings, so **a one-syllable keyword is a bug waiting to happen**: `"술"` used to sit in the
  dinner row and matched 기술/예술/수술/미술, and this user talks about 개발·AI constantly — one
  "기술" would mark dinner as already logged (killing the 20:30 slot's only real subject) and hand
  `_recent_comparable` a nonsense pairing like `저녁 식사("술"): … 기술 …`. It is spelled out as
  술자리/음주/맥주/소주/반주 now; keep new keywords at two syllables or more.
- **`_missing_coverage` and `_recent_comparable` are deliberate opposites, and the second one is
  what actually pulls feelings out.** Naming an empty slot gets one more fact back; measured over
  2026-08-13~09-13, only **1 of 175** user messages contained any 감정·소감 word at all, and only
  **10 of 256** bot messages contained a comparison ("지난번/평소/…만에") even though the persona has
  demanded them all along — the rule was there, the *data* to compare against was not.
  `_recent_comparable(today_facts, date_str)` fills that in: for each `CHECKIN_COVERAGE` topic that
  today's facts **already** cover, it searches Daily Notes for the specific keyword that matched
  (so "데드리프트" looks up deadlift records, not generic "운동") and hands the check-in the most
  recent *earlier* line as `{last_comparable}`. A difference like "지난주엔 8세트, 오늘은 7세트"
  can't be answered with another fact, so the reply comes back as a feeling. Two filters are
  load-bearing: notes dated `>= date_str` are skipped (a retroactive edit can leave today's or a
  later note already written), and `_is_comparable_line` drops headings/frontmatter — every note has
  `## 🍱 점심`, so without it a "점심" lookup returns the *section title* and the bot says "지난번
  점심은 점심이셨네요" (this actually came out of the first dry run against the real vault). The
  emotion topic itself is excluded via `COMPARABLE_EXCLUDED`: comparing feelings turns into
  "지난번엔 뿌듯하셨는데", which pressures rather than invites.
- **`process_user_message` gets yesterday's note verbatim (`_yesterday_note`), and that is not
  redundant with the wiki profile.** `나.md` is a months-long synthesis — it says the user usually
  wakes at 07:30–07:40 on weekdays, so it can catch "평소와 다르다" but never "어제와 다르다"; and
  the wiki only rebuilds at 02:00, so yesterday is often not in it at all. One Daily Note is ~600
  bytes, which is why this is the cheap fix for the comparison problem on the conversation side (the
  check-in side is `_recent_comparable`). Missing note (before midnight synthesis) or a malformed
  `date_str` both degrade to `YESTERDAY_NOTE_MISSING` rather than raising — this runs while
  assembling the prompt for a message the user is waiting on.
- **A failed check-in is retried once, 20 minutes later.** `evaluate_proactive_checkin` marks total
  failure with `failed: True` so `run_proactive_checkin_job` can tell "the LLM decided not to speak"
  (normal, and by far the common case) from "the LLM never answered". The in-function retries
  (5s/15s) only clear a momentary `503`; a network outage lasting minutes kills all three attempts
  the same way, which is how the **first ever** 22:30 회고 check-in died on 2026-09-13 (DNS
  resolution failure ×3) — and that slot is the only one all day that asks how the day felt.
  The retry job carries `is_retry=True` so a second failure just logs and stops; without that flag a
  long outage would grow a 20-minute job chain all night. Nothing is said to the user either way —
  a check-in is the bot's own initiative, so a missed one is not a broken promise.
- **The bot is a self-log by default, and two prompt rules exist purely to stop people being
  flattened into props.** Measured over 2026-08-12~09-13: of 346 extracted facts only 38 (11%)
  contained a person's name, and almost all of those were "누구와 무엇을 먹었다" — the person as a
  companion, never the subject. The most-collected person in the whole dataset (박재오, 17 facts) has
  a wiki page that is **17 lunch menus and nothing else**, while the richest person page in the vault
  (최서영, 7.1KB with a career table) came entirely from the KakaoTalk import, not from this bot. Two
  causes, both in the prompts. (1) `process_message.md`'s extraction rules had no notion of a fact
  *about someone else*, so news like "형찬이가 KISA 가서 힘들대" survived only as one line in that
  day's note; it now asks for a fact with **that person as the subject**, and `daily_note.md` is told
  to keep it as its own `[[이름]]` line rather than folding it into the meal sentence — the wiki
  compile is what later routes it to the person's page, and a companion list gives it nothing to
  route. (2) `persona.md`'s per-activity guide listed "함께 드신 분" for meals, so every single meal
  guide asked for a name the bot already had; it now says that re-collecting a familiar name is not
  new information and to go one layer deeper on people who already recur. Both keep the existing
  guardrails: don't invent what wasn't said (extended explicitly to other people's inner states),
  and the people-guide is a suggestion that is fine to ignore, never a follow-up interrogation.
- **Prompts are data, not code.** `app/prompts/*.md` are loaded at runtime (`config.get_prompt`) and
  filled in with a trivial `{placeholder}` string-replace (`llm_engine.render_template` — not
  Jinja, no escaping, no conditionals). To change bot behavior/tone/output format, edit the `.md`
  files first; only touch the Python if the *data passed in* needs to change.
- **`target_chat_id` (who proactive jobs message) lives as module state in `app/scheduler.py`,
  defaulted at import time from `ALLOWED_TELEGRAM_USER_ID`.** A Telegram private-chat `chat_id`
  equals the other party's `user_id`, so this works for the single-user case this bot is built for.
  This default exists specifically so a bot restart doesn't leave proactive check-ins/midnight
  notes silently skipped until the user happens to send a message first (this actually happened in
  production once — see git log).
- **No embeddings / vector DB.** This bot used to embed Daily Notes into ChromaDB for retrieval;
  that's fully removed. It still does a form of retrieval, just not vector-based — see
  `app/wiki_reader.py` below.
- **Wiki maintenance and wiki reading are two separate, asymmetric relationships.** Building and
  updating `wiki/` (turning `raw/`/`Daily Notes/` into `wiki/나.md`, `wiki/people/*.md`, etc.) is
  entirely the job of a **completely separate project** — an LLM Wiki built and maintained by
  Claude Code sessions — which is not part of this repo; never write into `wiki/` from here. But
  this bot *does* read `wiki/` at runtime, via `app/wiki_reader.py`:
  - `get_wiki_profile()` reads `wiki/나.md` verbatim and replaces what used to be a static
    `app/prompts/user_profile.md` (now deleted) in all three LLM call sites.
  - `search_wiki()` matches wiki page **filenames** against the user's message text — no embeddings,
    just substring containment, relying on the wiki's own convention that a page's filename equals
    the `[[wikilink]]` text used to refer to it, so a mentioned name/place *is* the search key.
    Matched pages are injected into `process_user_message`'s prompt as `{wiki_context}`. Short common
    page titles (e.g. `집`, `회사`) will over-match; that's a known/accepted tradeoff, not a bug.
  - `get_upcoming_occasions(today, horizon_days=7)` parses `wiki/schedule/*.md` and returns the
    entries falling inside the horizon **with the date already computed** (`내일 (2026-08-31 월): …`),
    alongside — not instead of — the raw `get_schedule_context()` text. Both go into the check-in and
    the conversation prompt. Handing the model only the raw file means it has to do the date
    arithmetic itself every time, and **it gets lunar birthdays wrong**: asked on 2026-08-26 when his
    mother's birthday was, the bot converted 음력 7/19 to 양력 8/30 (correct: 8/31), repeated 8/30
    when explicitly asked to double-check, and then volunteered that wrong date in the 8/27 22:30
    check-in — the user had to correct it. `korean_lunar_calendar` does the conversion now, and its
    import is optional: if the package is missing, lunar entries are skipped and solar ones still
    work rather than the whole check-in dying. Recurring entries search the previous/current/next
    year and take the earliest date not yet past — 음력 12-12 lands in the *following* solar January,
    so looking only at the current year would miss the one that is days away. Parsing is deliberately
    loose for the same reason the compile-log parsing is (the format belongs to `wiki-AGENTS.md`, not
    here): unparseable lines are skipped, the `(양력)`/`(음력)` marker is optional and defaults to
    solar because real entries omit it, and cross-listed duplicates (the same date and the same first
    `[[wikilink]]` appearing in both 기념일.md and 일정.md, which the wiki does on purpose) collapse to
    one line — an entry with **no** wikilink keys the dedup on its own description instead, since
    treating "no link" as one shared key silently dropped every same-day entry after the first, and
    half the 기일 lines (큰이모, 외할머니, one of the two 작은아빠) carry no link at all.
    **One recurring line can also carry several entries, and `_split_recurring_entries` is what
    pulls them apart.** 기념일.md's own header says one entry per line, but a real line reads
    `- 11-10 (양력): [[김성훈]] 생일 · 10-19 (양력): [[정수민]] 생일 · 08-08 (양력): [[허환]] 생일`,
    and taking only the first match broke this feature in both directions: the trailing two birthdays
    were never returned at all (2026-10-19 itself reported "가까운 기념일 없음"), and the first one's
    description carried `10-19 (양력):` into the prompt — a computed `D-2` label handed over with two
    *un*computed dates beside it, which is the same shape as the lunar bug this function exists to
    kill. A second entry counts only when it is separated from the previous description by
    `_ENTRY_SEPARATORS`, and the first must sit right at the `- ` — descriptions are full of loose
    numbers (`2021-04-12 별세`, `49재는 5/28 청주`), and without both guards they parse as extra
    anniversaries, and a one-off line's `- 2026-11-22: …` tail parses as an annual one.
  - If `WIKI_DIR` doesn't exist (default `OBSIDIAN_VAULT_PATH/wiki`), these functions fall back to
    empty/default output rather than erroring — don't add directory creation for it anywhere
    (`ensure_directories()` deliberately excludes `WIKI_DIR`; this bot must never create or write
    into wiki paths).
- **`app/wiki_health.py` watches whether that separate wiki pipeline is actually running, because when it
  fails it fails silently.** The vault's own 02:00 cron runs `claude -p "compile"`, and on
  2026-09-12 that run was cut off by an API 429 ("You've hit your session limit") while the cron
  script still logged `exit code: 0` — `claude -p` exits 0 even on an API error, so the exit code is
  worthless as a signal. Nobody found out. Left unattended this degrades the bot quietly: the
  `wiki/schedule/` dates behind proactive check-ins go stale, `wiki/나.md` stops growing, and
  `search_memory` stops finding recent events. The check looks at exactly two things, and reports
  whichever fires: (a) the ingest cursor in `wiki/log.md` (`기준: YYYY-MM-DD`) vs. yesterday — the
  honest "how far behind is the wiki" measure, and (b) whether *today's* compile log under
  `COMPILE_LOG_DIR` (default `OBSIDIAN_VAULT_PATH/.compile-logs`) ended cleanly. Both are needed:
  the 9/12 failure advanced the cursor to 9/11 *before* dying, so (a) alone saw nothing wrong, while
  a cron that never runs at all shows up only in (a). Deliberately **not** a signal: "there is no log
  for today" on its own — that would false-alarm the moment the cron schedule changes, and a wiki
  that genuinely fell behind is caught by (a) anyway. Log parsing is deliberately loose (the format
  is not ours and varies: JSON one-liner from `--output-format json`, plain prose from a manual run,
  or just a start line from an interrupted one), and an unreadable/reworded cursor line makes the
  check go silent rather than cry wolf — the wording belongs to `wiki-AGENTS.md`, not to this repo.
  The alert job in `app/scheduler.py` writes the message to `chat_logs` but **deliberately skips
  `save_raw_chat_log`**: `raw/` is the compile's *input*, so logging "your compile failed" there
  would have the next compile ingest it as that day's diary content.
- **`wiki-AGENTS.md` is a real, portable, committed copy of the wiki vault's operating rules**
  (ingest/query/lint — read by Claude Code, or another AI coding agent, running *inside* that vault;
  this bot's Python code never reads it). Unlike everything else that touches the wiki, this file is
  intentionally checked in as actual content, not just a reference to an external path — the goal is
  that anyone cloning this repo can `cp wiki-AGENTS.md /path/to/their/vault/AGENTS.md` and get a
  working wiki setup, and that changing this bot's behavior and changing the wiki's rules can happen
  in the same commit. It is **not** kept in sync with any specific live vault automatically — if the
  rules change, update both copies by hand.
- **`bot.sh` verifies PID identity, not just liveness**, before `stop`/`status` act on a PID —
  it checks `/proc/$pid/cmdline` for this bot's absolute entrypoint path, because a stale PID file
  pointing at a reused PID would otherwise let it signal an unrelated process.

## Testing

- Tests import through the package (`from app import scheduler`, `from app.config import ...`) and
  `conftest.py` puts the repo root on `sys.path`, so `pytest` must run from the repo root.
- `tests/conftest.py` sets `OBSIDIAN_VAULT_PATH`/`DB_PATH`/`LOG_DIR` to a fresh temp directory
  *before any project module is imported*. This works because `python-dotenv`'s `load_dotenv()`
  defaults to `override=False`, so env vars set first win over `.env`. This is the only thing
  standing between `pytest` and the real production vault/DB — don't import `config`/`database`/etc.
  anywhere in a way that could run before `conftest.py` does.
- `llm_engine.provider.available` is `False` whenever both `GEMINI_API_KEY` and `ANTHROPIC_API_KEY`
  are unset (true in tests — conftest blanks both), so `process_user_message`/
  `evaluate_proactive_checkin`/`generate_daily_note_markdown` naturally exercise their no-API
  fallback paths with no mocking needed. To test the actual generation path, monkeypatch
  `llm_engine.provider` with a fake object implementing `.available`/`.generate_text` (see
  `_FlakyProvider` in `tests/test_llm_engine.py`) or `.generate_with_tools` (see
  `_FakeProvider`/`_ToolCallingProvider`/`_FlakyToolProvider` in the same file) and monkeypatch
  `llm_engine.asyncio.sleep` (an async no-op) to skip real retry delays — all three functions are
  `async def`, so their tests are `async def test_...` too (`pytest.ini` sets `asyncio_mode = auto`,
  no decorator needed) and call them with `await`. `app/bot.py`'s tests follow the same shape: any
  `process_user_message` fake assigned via `monkeypatch.setattr(bot, "process_user_message", ...)`
  must itself be `async def` since `handle_message` now `await`s it.
  `tests/test_llm_providers.py`
  covers `get_provider()`'s branching, each provider's `.available` logic, and each provider's
  `generate_with_tools` tool-call loop directly — by constructing the provider with
  `GeminiProvider.__new__(GeminiProvider)` (skips `__init__`, so no real API key needed) and
  assigning a fake `._client` that mimics the SDK response shapes those tests were built against
  (see the AGENTS.md architecture note above about the real vs. documented Gemini shape). When
  changing `generate_with_tools` for either provider, re-verify against the live API — the mocks
  encode the *observed* shape, and a docs-consistent-but-wrong change would still pass them.

## Git workflow

- Personal single-maintainer project: commits go straight to `main`, no feature branches.
- Always show `git diff`/`git status` and get explicit confirmation before committing — never commit
  on an implicit "looks good".
- Commit messages are Korean, with a short subject line and a bulleted body explaining what changed
  and *why* (not just what) — check recent `git log` for tone/format before writing one.
