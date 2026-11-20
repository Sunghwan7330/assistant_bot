"""
과거 메시지를 "그 메시지가 도착한 순간"의 상태로 되돌려 다시 처리해 보고, provider·프롬프트
버전끼리 답변을 나란히 비교한다. 운영 코드는 건드리지 않는다.

    # 기준 답안 (CLI builtin)
    venv/bin/python scripts/replay_eval.py run --provider cli-builtin --name reference
    # 비교 대상
    venv/bin/python scripts/replay_eval.py run --provider gemini --name gemini-v1
    # 나란히 보기 (eval_runs/report.md)
    venv/bin/python scripts/replay_eval.py report reference gemini-v1
    # 기준 답안 대비 채점 (Claude CLI, 구독) → eval_runs/gemini-v1/judge.json
    venv/bin/python scripts/replay_eval.py judge gemini-v1

케이스는 scripts/replay_cases.json. 메시지마다 스냅샷을 만든다:
  - DB: 그 메시지까지의 chat_logs, 그 시각까지의 today_facts·reminders만 남긴 사본
  - 볼트: Daily Notes는 그 날짜 이전 것만, raw는 그 메시지 줄까지만
  - 위키: 현재 것 그대로. 볼트에 히스토리가 없어 되돌릴 수 없다. 메시지가 오래될수록
    그 뒤의 일이 위키에 섞여 있으므로 케이스는 최근 메시지 위주로 고른다.
프롬프트는 llm_engine.build_process_message_prompt를 그대로 쓰고, 경로 설정은 환경변수로
스냅샷을 가리키게 한 자식 프로세스에서 돈다(app.config가 import 시점에 경로를 읽으므로).

결과(eval_runs/)에는 개인 대화가 그대로 들어가므로 .gitignore에 있다. 커밋하지 말 것.
"""
import argparse
import json
import os
import re
import shutil
import sqlite3
import subprocess
import sys
import time
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
CASES_FILE = ROOT / "scripts" / "replay_cases.json"
EVAL_DIR = ROOT / "eval_runs"
PROVIDERS = ("cli-builtin", "cli-mcp", "gemini", "claude")
_RAW_LINE_TIME = re.compile(r"\[(\d\d:\d\d:\d\d)\]")


# ---------------------------------------------------------------------------
# 스냅샷
# ---------------------------------------------------------------------------

def _resolve_case(case, conn):
    """케이스에 at(도착 시각)과 text를 채운다. chat_log_id가 있으면 DB에서 읽는다."""
    if "chat_log_id" in case:
        row = conn.execute(
            "SELECT timestamp, sender, message_text FROM chat_logs WHERE id = ?", (case["chat_log_id"],)
        ).fetchone()
        if row is None or row[1] != "user":
            raise SystemExit(f"{case['id']}: chat_logs.id={case['chat_log_id']}가 사용자 메시지가 아님")
        return {**case, "at": row[0], "text": row[2]}
    return case


def _snapshot_db(src_db, dst_db, case):
    if dst_db.exists():
        dst_db.unlink()
    src = sqlite3.connect(f"file:{src_db}?mode=ro", uri=True)
    dst = sqlite3.connect(dst_db)
    src.backup(dst)
    src.close()
    at = case["at"]
    if "chat_log_id" in case:
        dst.execute("DELETE FROM chat_logs WHERE id > ?", (case["chat_log_id"],))
    else:
        # 가상 메시지: 운영에서처럼 LLM 호출 전에 대화 기록에 먼저 들어간 상태로 만든다.
        dst.execute("DELETE FROM chat_logs WHERE timestamp > ?", (at,))
        dst.execute("INSERT INTO chat_logs (timestamp, sender, message_text) VALUES (?, 'user', ?)",
                    (at, case["text"]))
    dst.execute("DELETE FROM today_facts WHERE timestamp > ?", (at,))
    dst.execute("DELETE FROM reminders WHERE created_at > ?", (at,))
    dst.commit()
    dst.close()


def _snapshot_vault(vault, wiki_dir, dst, case):
    day, hms = case["at"][:10], case["at"][11:]
    if dst.exists():
        shutil.rmtree(dst)
    shutil.copytree(wiki_dir, dst / "wiki")
    (dst / "Daily Notes").mkdir(parents=True)
    (dst / "raw").mkdir()
    for f in os.listdir(vault / "Daily Notes"):
        if f[:10] < day:
            shutil.copy(vault / "Daily Notes" / f, dst / "Daily Notes" / f)
    for f in os.listdir(vault / "raw"):
        if f[:10] < day:
            shutil.copy(vault / "raw" / f, dst / "raw" / f)
        elif f[:10] == day:
            # 그 메시지 줄(같은 초)까지 포함 — 운영에선 LLM 호출 전에 raw에 먼저 적힌다.
            kept = []
            for line in (vault / "raw" / f).read_text(encoding="utf-8").splitlines(keepends=True):
                m = _RAW_LINE_TIME.match(line)
                if m and m.group(1) > hms:
                    break
                kept.append(line)
            (dst / "raw" / f).write_text("".join(kept), encoding="utf-8")


def make_snapshot(case, snapshot_dir):
    """실행마다 따로 만든다 — 두 실행을 동시에 돌려도 서로의 스냅샷을 덮어쓰지 않게."""
    from app.config import DB_PATH, OBSIDIAN_VAULT_PATH, WIKI_DIR
    base = snapshot_dir / case["id"]
    base.mkdir(parents=True, exist_ok=True)
    _snapshot_db(Path(DB_PATH), base / "assistant.db", case)
    _snapshot_vault(Path(OBSIDIAN_VAULT_PATH), Path(WIKI_DIR), base / "vault", case)
    (base / "case.json").write_text(json.dumps(case, ensure_ascii=False, indent=1), encoding="utf-8")
    return base


# ---------------------------------------------------------------------------
# 자식 프로세스: 스냅샷 환경에서 한 케이스를 한 provider로 처리
# ---------------------------------------------------------------------------

def _make_provider(name):
    from app import llm_providers as P
    if name in ("cli-builtin", "cli-mcp"):
        P.CLAUDE_CLI_TOOLS = name.split("-")[1]
        return P.ClaudeCliProvider()
    if name == "gemini":
        return P.GeminiProvider()
    if name == "claude":
        return P.ClaudeProvider()
    raise SystemExit(f"알 수 없는 provider: {name}")


def _tool_lines(log_file):
    if not log_file.exists():
        return []
    keep = ("[Tool]", "[CLI Tool]", "[ClaudeCliProvider]", "재시도")
    lines = []
    for line in log_file.read_text(encoding="utf-8").splitlines():
        for marker in keep:
            if marker in line:
                lines.append(line[line.index(marker) if marker != "재시도" else 0:][:300])
                break
    return lines


def child(case_file, provider_name, out_file):
    import asyncio
    from app import llm_engine as L
    from app.bot import RECENT_HISTORY_LIMIT
    from app.bot_tools import TOOL_SPECS, execute_tool
    from app.database import get_recent_chat_logs, get_today_facts

    case = json.loads(Path(case_file).read_text(encoding="utf-8"))
    now = datetime.strptime(case["at"], "%Y-%m-%d %H:%M:%S")
    date_str = case["at"][:10]
    prompt = L.build_process_message_prompt(
        case["text"], get_recent_chat_logs(limit=RECENT_HISTORY_LIMIT), get_today_facts(date_str), date_str, now,
    )
    provider = _make_provider(provider_name)
    result = {"case": case["id"], "provider": provider_name, "at": case["at"], "text": case["text"],
              "why": case.get("why", ""), "prompt_chars": len(prompt)}

    async def attempt():
        return await asyncio.to_thread(provider.generate_with_tools, prompt, tools=TOOL_SPECS,
                                       tool_executor=execute_tool, max_rounds=L.PROCESS_MESSAGE_MAX_ROUNDS,
                                       require_tool=L.needs_lookup(case["text"]))

    # Gemini 무료 등급은 분당 15회라 429가 나면 30초쯤 기다려야 풀린다.
    delays = (20, 40, 60) if provider_name == "gemini" else L.BACKGROUND_RETRY_DELAYS
    started = time.monotonic()
    try:
        raw = asyncio.run(L._with_retries(f"replay {case['id']}", delays, attempt))
        result["raw"] = raw
        try:
            result.update(L.parse_llm_json(raw))
        except Exception as e:
            result["error"] = f"JSON 파싱 실패: {e}"
    except Exception as e:
        result["error"] = f"{type(e).__name__}: {e}"
    result["elapsed"] = round(time.monotonic() - started, 1)
    result["tools"] = _tool_lines(Path(os.environ["LOG_DIR"]) / "app.log")
    Path(out_file).write_text(json.dumps(result, ensure_ascii=False, indent=1), encoding="utf-8")


# ---------------------------------------------------------------------------
# run / report
# ---------------------------------------------------------------------------

def _load_cases(only):
    cases = json.loads(CASES_FILE.read_text(encoding="utf-8"))
    if only:
        wanted = set(only.split(","))
        cases = [c for c in cases if c["id"] in wanted]
        missing = wanted - {c["id"] for c in cases}
        if missing:
            raise SystemExit(f"없는 케이스: {', '.join(sorted(missing))}")
    return cases


def _git_state():
    def git(*args):
        return subprocess.run(["git", *args], cwd=ROOT, capture_output=True, text=True).stdout.strip()
    return {"commit": git("rev-parse", "--short", "HEAD"), "dirty": bool(git("status", "--porcelain"))}


def run(args):
    from app.config import DB_PATH
    out_dir = EVAL_DIR / (args.name or args.provider)
    out_dir.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(f"file:{DB_PATH}?mode=ro", uri=True)
    cases = [_resolve_case(c, conn) for c in _load_cases(args.cases)]
    conn.close()

    def one(case):
        base = make_snapshot(case, out_dir / "snapshots")
        log_dir = out_dir / "logs" / case["id"]
        shutil.rmtree(log_dir, ignore_errors=True)
        env = {
            **os.environ,
            "OBSIDIAN_VAULT_PATH": str(base / "vault"),
            "WIKI_DIR": str(base / "vault" / "wiki"),
            "DB_PATH": str(base / "assistant.db"),
            "LOG_DIR": str(log_dir),
            "PYTHONPATH": str(ROOT),
        }
        out_file = out_dir / f"{case['id']}.json"
        proc = subprocess.run(
            [sys.executable, __file__, "_child", str(base / "case.json"), args.provider, str(out_file)],
            env=env, cwd=ROOT, capture_output=True, text=True,
        )
        if proc.returncode != 0:
            return case["id"], f"자식 프로세스 실패: {proc.stderr.strip()[-300:]}"
        r = json.loads(out_file.read_text(encoding="utf-8"))
        if r.get("error"):
            return case["id"], f"오류: {r['error'][:150]}"
        return case["id"], f"{r['elapsed']}s, 도구 {sum('Tool]' in t for t in r['tools'])}회"

    meta = {"provider": args.provider, "started": datetime.now().isoformat(timespec="seconds"),
            "env_model": {k: os.environ[k] for k in ("GEMINI_MODEL", "CLAUDE_MODEL", "CLAUDE_CLI_MODEL") if k in os.environ},
            **_git_state()}
    (out_dir / "meta.json").write_text(json.dumps(meta, ensure_ascii=False, indent=1), encoding="utf-8")
    with ThreadPoolExecutor(args.jobs) as ex:
        for case_id, status in ex.map(one, cases):
            print(f"  {case_id:22} {status}", flush=True)
    print(f"→ {out_dir}")


def _quote(text):
    return "\n".join(f"> {line}" if line.strip() else ">" for line in str(text).splitlines()) or "> (빈 답변)"


def report(args):
    runs = args.runs
    results = {}
    for name in runs:
        d = EVAL_DIR / name
        if not d.is_dir():
            raise SystemExit(f"없는 실행: {name}")
        for f in d.glob("*.json"):
            if f.name != "meta.json":
                r = json.loads(f.read_text(encoding="utf-8"))
                results.setdefault(r["case"], {})[name] = r

    order = [c["id"] for c in json.loads(CASES_FILE.read_text(encoding="utf-8"))]
    out = [f"# 재생 비교: {' vs '.join(runs)}", ""]
    for name in runs:
        meta_file = EVAL_DIR / name / "meta.json"
        if meta_file.exists():
            meta = json.loads(meta_file.read_text(encoding="utf-8"))
            out.append(f"- **{name}**: {meta['provider']} @ {meta['commit']}{' (dirty)' if meta['dirty'] else ''}, {meta['started']}")
    for case_id in [c for c in order if c in results] + sorted(set(results) - set(order)):
        by_run = results[case_id]
        first = next(iter(by_run.values()))
        out += ["", "---", "", f"## {case_id}", f"*{first['why']}* — {first['at']}", "", _quote(first["text"])]
        for name in runs:
            r = by_run.get(name)
            out += ["", f"### {name}"]
            if r is None:
                out.append("(실행 안 됨)")
                continue
            tools = [t for t in r.get("tools", []) if "Tool]" in t]
            out.append(f"{r.get('elapsed')}s · 도구 {len(tools)}회 · target_date {r.get('target_date')} · "
                       f"facts {len(r.get('extracted_facts') or [])}개"
                       + (f" · 알림 {r['reminder_intent']}" if r.get("reminder_intent") else ""))
            if r.get("error"):
                out.append(f"\n**오류**: {r['error']}")
            out += ["", _quote(r.get("response_text", ""))]
            if tools:
                out += ["", "<details><summary>도구 호출</summary>", ""]
                out += [f"- `{t[:200]}`" for t in tools]
                out += ["", "</details>"]
            if r.get("extracted_facts"):
                out += ["", "<details><summary>추출된 사실</summary>", ""]
                out += [f"- {f}" for f in r["extracted_facts"]]
                out += ["", "</details>"]
    target = Path(args.out) if args.out else EVAL_DIR / "report.md"
    target.write_text("\n".join(out) + "\n", encoding="utf-8")
    print(f"→ {target}")


JUDGE_PROMPT = """너는 개인 비서 텔레그램 봇의 답변을 평가한다. 사용자는 하루 일과나 질문을 보내고,
봇은 사용자의 기록(위키·일기)을 참고해 비서답게 답해야 한다. 봇은 사용자 프로필(이름 포함)·
최근 대화·다가오는 일정·기록 보관소를 볼 수 있다. 그러니 사용자 메시지에 없는 내용이
나왔다고 해서 지어낸 것으로 단정하지 마라.

[이 메시지 직전까지의 최근 대화]
{history}

[사용자 메시지] ({at})
{text}

[기준 답변 A] — 기록을 충분히 찾아본 강한 모델의 답. 정답은 아니다. A도 틀릴 수 있다.
{ref}

[평가 대상 B]
{cand}

B를 다음 기준으로 1~5점 매겨라.
- memory: 사용자 기록(과거 일, 사람, 이전과의 비교)을 구체적으로 활용했는가. 일반론만 있으면 1~2.
- usefulness: 비서로서 실용 정보·조언·다음 행동 제안이 구체적인가.
- tone: 자연스러운가. 판에 박힌 인사, 구체적 항목 없는 "기록으로 남겨두시면 좋겠습니다"류 권유,
  되묻는 질문으로 끝내기, 사용자가 말하지 않은 감정 지어내기, 메시지와 무관한 내용 끼워 넣기는 감점.
  (일기에 남길 구체적 항목을 짚어 주는 제안 하나는 이 봇의 의도된 기능이므로 감점하지 않는다.)
- errors: B의 사실 오류를 짧게 나열 (없으면 빈 배열). **오류로 적기 전에 반드시 기록 보관소
  (Grep/Read)나 위 최근 대화로 확인하라.** 근거가 있으면 오류가 아니다. 확인해도 근거가 없거나
  기록과 모순될 때만 적는다. 관련 없는 내용을 끼워 넣은 것은 오류가 아니라 tone 감점이다.
- vs_reference: B가 A보다 "worse" / "similar" / "better" 중 무엇인가.

JSON만 출력: {{"memory": n, "usefulness": n, "tone": n, "errors": [...], "vs_reference": "...", "note": "한 문장"}}"""


def judge_child(pair_file, out_file):
    """스냅샷 환경에서 채점한다. 채점자도 기록을 직접 확인할 수 있어야 '지어냈다'를 가릴 수 있다."""
    from app import llm_providers as P
    from app.database import get_recent_chat_logs
    from app.llm_engine import _format_recent_history, parse_llm_json
    ref, cand = json.loads(Path(pair_file).read_text(encoding="utf-8"))
    history = get_recent_chat_logs(limit=9)[:-1]  # 마지막은 이번 메시지 자체
    prompt = JUDGE_PROMPT.format(history=_format_recent_history(history, limit=8), at=cand["at"], text=cand["text"],
                                 ref=ref.get("response_text", ""),
                                 cand=cand.get("response_text") or f"(답변 없음: {cand.get('error')})")
    try:
        result = parse_llm_json(P.ClaudeCliProvider()._generate_with_builtin_tools(prompt))
    except Exception as e:
        result = {"error": str(e)[:200]}
    Path(out_file).write_text(json.dumps(result, ensure_ascii=False), encoding="utf-8")


def judge(args):
    run_dir, ref_dir = EVAL_DIR / args.run, EVAL_DIR / args.reference
    pairs = []
    for f in sorted(run_dir.glob("*.json")):
        if f.name in ("meta.json", "judge.json"):
            continue
        ref_file = ref_dir / f.name
        if ref_file.exists():
            pairs.append((json.loads(ref_file.read_text(encoding="utf-8")), json.loads(f.read_text(encoding="utf-8"))))

    work = run_dir / "judge_work"
    work.mkdir(exist_ok=True)

    def one(pair):
        ref, cand = pair
        base = run_dir / "snapshots" / cand["case"]
        pair_file, out_file = work / f"{cand['case']}.in.json", work / f"{cand['case']}.out.json"
        pair_file.write_text(json.dumps(pair, ensure_ascii=False), encoding="utf-8")
        env = {**os.environ, "OBSIDIAN_VAULT_PATH": str(base / "vault"), "WIKI_DIR": str(base / "vault" / "wiki"),
               "DB_PATH": str(base / "assistant.db"), "LOG_DIR": str(work / "logs" / cand["case"]),
               "PYTHONPATH": str(ROOT)}
        proc = subprocess.run([sys.executable, __file__, "_judge", str(pair_file), str(out_file)],
                              env=env, cwd=ROOT, capture_output=True, text=True)
        if proc.returncode != 0 or not out_file.exists():
            return cand["case"], {"error": proc.stderr.strip()[-200:]}
        return cand["case"], json.loads(out_file.read_text(encoding="utf-8"))

    # 이미 채점된 케이스는 다시 하지 않는다 (사용량 한도 등으로 일부만 실패했을 때).
    judge_file = run_dir / "judge.json"
    previous = json.loads(judge_file.read_text(encoding="utf-8")) if judge_file.exists() and not args.all else {}
    done = {k: v for k, v in previous.items() if "memory" in v}
    pairs = [p for p in pairs if p[1]["case"] not in done]
    with ThreadPoolExecutor(args.jobs) as ex:
        scores = {**done, **dict(ex.map(one, pairs))}
    (run_dir / "judge.json").write_text(json.dumps(scores, ensure_ascii=False, indent=1), encoding="utf-8")
    ok = [v for v in scores.values() if "memory" in v]
    for case_id, v in scores.items():
        if "memory" in v:
            print(f"  {case_id:22} 기억{v['memory']} 실용{v['usefulness']} 말투{v['tone']} "
                  f"{v['vs_reference']:8} 오류{len(v['errors'])} — {v.get('note', '')[:70]}")
        else:
            print(f"  {case_id:22} 채점 실패: {v.get('error')}")
    if ok:
        avg = lambda k: sum(v[k] for v in ok) / len(ok)
        verdicts = {k: sum(v["vs_reference"] == k for v in ok) for k in ("worse", "similar", "better")}
        print(f"평균: 기억 {avg('memory'):.1f} / 실용 {avg('usefulness'):.1f} / 말투 {avg('tone'):.1f} · "
              f"오류 {sum(len(v['errors']) for v in ok)}건 · 기준 대비 {verdicts}")


def main():
    if len(sys.argv) >= 2 and sys.argv[1] == "_child":
        child(*sys.argv[2:5])
        return
    if len(sys.argv) >= 2 and sys.argv[1] == "_judge":
        judge_child(*sys.argv[2:4])
        return
    sys.path.insert(0, str(ROOT))
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    sub = parser.add_subparsers(dest="cmd", required=True)
    p_run = sub.add_parser("run", help="케이스를 재생해서 eval_runs/<name>/에 저장")
    p_run.add_argument("--provider", choices=PROVIDERS, required=True)
    p_run.add_argument("--name", help="결과 디렉토리 이름 (기본: provider 이름)")
    p_run.add_argument("--cases", help="쉼표로 구분한 케이스 id (기본: 전부)")
    p_run.add_argument("--jobs", type=int, default=4, help="동시에 돌릴 케이스 수")
    p_report = sub.add_parser("report", help="여러 실행 결과를 나란히 놓은 markdown 생성")
    p_report.add_argument("runs", nargs="+")
    p_report.add_argument("--out")
    p_judge = sub.add_parser("judge", help="기준 답안 대비 채점 (Claude CLI)")
    p_judge.add_argument("run")
    p_judge.add_argument("--reference", default="reference")
    p_judge.add_argument("--jobs", type=int, default=5)
    p_judge.add_argument("--all", action="store_true", help="이미 채점된 케이스도 다시 채점")
    args = parser.parse_args()
    {"run": run, "report": report, "judge": judge}[args.cmd](args)


if __name__ == "__main__":
    main()
