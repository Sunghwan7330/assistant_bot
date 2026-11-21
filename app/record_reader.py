"""
기록 보관소(위키, Daily Notes, raw) 전체를 읽기 전용으로 훑는 함수들. bot_tools의
grep_records / read_record / list_records가 이걸 그대로 감싼다.

왜 따로 있나: read_daily_note / read_wiki_page / search_memory는 "일기 한 편, 위키
한 장, 키워드 하나"라서 모델이 기록을 훑어볼 수가 없다. 2026-12-02 과거 메시지 재생에서
Claude CLI에 내장 Read/Grep을 열어주자 답변이 눈에 띄게 구체적이고 정확해졌다(예: "요즘
운동 얼마나 했더라?" → 도구 3개로는 "9월 초가 마지막", 직접 읽으니 11/26 스쿼트). 같은
능력을 provider와 무관하게 주려고 CLI의 Grep/Read/Glob에 해당하는 것을 여기 만든다.

경로는 항상 보관소 루트 기준 상대경로("wiki/people/x.md", "Daily Notes/2026-11-30.md")이고,
세 폴더 밖으로 나가는 경로는 realpath로 풀어서 거부한다 — 인자는 LLM이 만든다. 보관소
루트의 AGENTS.md(위키 운영 지침)와 imports/(카톡 원본)는 일부러 열지 않는다.
"""
import os
import re
from typing import List, Optional, Tuple

from app.config import OBSIDIAN_VAULT_PATH, WIKI_DIR
from app.file_utils import read_text_file

# 위키 갱신 이력(150KB+). 거의 모든 키워드에 걸리는데 답변 재료가 아니다.
_EXCLUDED_FILES = {"log.md"}
MAX_GREP_MATCHES = 40
# 파일 하나가 결과를 독차지하지 않게. 파일 안에서는 **뒤쪽 줄**을 남긴다 — 위키 페이지는
# 날짜순으로 덧붙여지므로 뒤가 최근이다. 앞에서부터 40줄을 자르던 때는 "요즘 운동 얼마나
# 했더라?"에 43줄이 걸려 마지막 3줄(11/26 스쿼트 포함)이 잘리고, 모델은 11/18을 최근이라고 답했다.
MAX_MATCHES_PER_FILE = 12
MAX_LINE_CHARS = 300
MAX_READ_LINES = 300
_LABEL = "[Records]"


def _roots() -> List[Tuple[str, str]]:
    """(보이는 이름, 실제 경로). 위키는 WIKI_DIR 설정을 따르므로 볼트 밖에 있을 수도 있다."""
    vault = OBSIDIAN_VAULT_PATH
    return [
        ("wiki", WIKI_DIR),
        ("Daily Notes", os.path.join(vault, "Daily Notes")),
        ("raw", os.path.join(vault, "raw")),
    ]


def root_names() -> List[str]:
    return [name for name, _ in _roots()]


def resolve(rel_path: str) -> Optional[Tuple[str, str]]:
    """
    "wiki/people/x.md" → (실제 경로, 보이는 경로). 세 폴더 밖이거나 형식이 이상하면 None.
    "wiki" 처럼 폴더 이름만 줘도 된다.
    """
    rel = (rel_path or "").strip().strip("/").replace("\\", "/")
    if not rel:
        return None
    for name, real_root in _roots():
        if rel == name or rel.startswith(name + "/"):
            rest = rel[len(name):].lstrip("/")
            root = os.path.realpath(real_root)
            candidate = os.path.realpath(os.path.join(root, rest))
            if candidate != root and not candidate.startswith(root + os.sep):
                return None
            if os.path.basename(candidate) in _EXCLUDED_FILES:
                return None
            shown = name if candidate == root else f"{name}/{os.path.relpath(candidate, root)}"
            return candidate, shown
    return None


def _iter_md_files(real_dir: str, shown_dir: str):
    """날짜 이름 파일(Daily Notes, raw)이 최근 것부터 나오도록 역순으로 돈다."""
    entries = []
    for dirpath, dirnames, filenames in os.walk(real_dir):
        dirnames[:] = [d for d in dirnames if not d.startswith(".")]
        for f in filenames:
            if f.endswith(".md") and f not in _EXCLUDED_FILES:
                full = os.path.join(dirpath, f)
                entries.append((full, f"{shown_dir}/{os.path.relpath(full, real_dir)}".replace("//", "/")))
    entries.sort(key=lambda e: e[1], reverse=True)
    return entries


def _compile(pattern: str) -> re.Pattern:
    try:
        return re.compile(pattern, re.IGNORECASE)
    except re.error:
        return re.compile(re.escape(pattern), re.IGNORECASE)


def grep_records(pattern: str, path: str = "wiki") -> str:
    """정규식(틀리면 글자 그대로)으로 줄 단위 검색. 결과: `경로:줄번호: 내용`."""
    pattern = (pattern or "").strip()
    if not pattern:
        return "검색어가 비어 있습니다."
    resolved = resolve(path or "wiki")
    if resolved is None:
        return f"'{path}'는 검색할 수 없는 경로입니다. {', '.join(root_names())} 또는 그 하위 경로만 됩니다."
    real, shown = resolved
    regex = _compile(pattern)

    files = [(real, shown)] if os.path.isfile(real) else _iter_md_files(real, shown) if os.path.isdir(real) else []
    if not files:
        return f"'{shown}' 경로가 없습니다."

    matches, total, clipped_files = [], 0, 0
    for full, shown_file in files:
        content = read_text_file(full, _LABEL)
        if content is None:
            continue
        hits = [(no, line) for no, line in enumerate(content.splitlines(), 1) if regex.search(line)]
        total += len(hits)
        if len(hits) > MAX_MATCHES_PER_FILE:
            clipped_files += 1
            hits = hits[-MAX_MATCHES_PER_FILE:]
        for no, line in hits:
            if len(matches) >= MAX_GREP_MATCHES:
                break
            text = line.strip()
            if len(text) > MAX_LINE_CHARS:
                # 아주 긴 줄은 첫 매칭 주변만 보여준다.
                m = regex.search(text)
                start = max(0, m.start() - MAX_LINE_CHARS // 2)
                text = ("…" if start else "") + text[start:start + MAX_LINE_CHARS] + "…"
            matches.append(f"{shown_file}:{no}: {text}")
    if not matches:
        return f"'{shown}'에서 '{pattern}'에 맞는 줄이 없습니다."
    head = f"'{shown}'에서 '{pattern}' {total}줄"
    if total > len(matches):
        head += (f" 중 {len(matches)}줄만 표시 — 파일마다 뒤쪽(최근) 줄 우선, 날짜 폴더는 최근 날짜부터."
                 " 더 보려면 경로를 좁히거나 read_record로 그 파일을 읽으세요")
    return head + ":\n" + "\n".join(matches)


def read_record(path: str, start_line: int = 1, max_lines: int = MAX_READ_LINES) -> str:
    resolved = resolve(path)
    if resolved is None:
        return f"'{path}'는 읽을 수 없는 경로입니다. {', '.join(root_names())} 하위의 파일만 됩니다."
    real, shown = resolved
    if os.path.isdir(real):
        return f"'{shown}'는 폴더입니다. list_records로 목록을 보세요."
    content = read_text_file(real, _LABEL) if os.path.isfile(real) else None
    if content is None:
        return f"'{shown}' 파일이 없습니다."
    lines = content.splitlines()
    start = max(1, int(start_line or 1))
    count = max(1, min(int(max_lines or MAX_READ_LINES), MAX_READ_LINES))
    chunk = lines[start - 1:start - 1 + count]
    body = "\n".join(f"{start + i}: {line}" for i, line in enumerate(chunk))
    more = start - 1 + count < len(lines)
    tail = f"\n(전체 {len(lines)}줄 중 {start}~{start + len(chunk) - 1}줄. 이어서 보려면 start_line={start + count})" if more else ""
    return f"[{shown}]\n{body}{tail}"


def list_records(path: str = "wiki") -> str:
    resolved = resolve(path or "wiki")
    if resolved is None:
        return f"'{path}'는 열 수 없는 경로입니다. {', '.join(root_names())} 또는 그 하위 폴더만 됩니다."
    real, shown = resolved
    if not os.path.isdir(real):
        return f"'{shown}' 폴더가 없습니다."
    dirs, files = [], []
    for entry in sorted(os.listdir(real)):
        if entry.startswith(".") or entry in _EXCLUDED_FILES:
            continue
        (dirs if os.path.isdir(os.path.join(real, entry)) else files).append(entry)
    if shown in ("Daily Notes", "raw") and len(files) > 30:
        # 날짜 파일이 수백 개라 다 나열하지 않는다.
        files = [f"… ({len(files) - 30}개 생략, {files[0][:10]}부터)"] + files[-30:]
    lines = [f"{d}/" for d in dirs] + files
    return f"[{shown}/]\n" + ("\n".join(lines) if lines else "(비어 있음)")
