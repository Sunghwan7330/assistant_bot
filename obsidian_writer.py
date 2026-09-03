import glob
import os
import re
from datetime import datetime
from typing import Any, Dict, List, Optional
from config import OBSIDIAN_VAULT_PATH
from logger import logger

_DATE_RE = re.compile(r"^\d{4}-\d{2}-\d{2}$")


def is_valid_date_str(date_str: str) -> bool:
    """
    YYYY-MM-DD 형식인지 검사한다. save_daily_note/read_daily_note 내부 검증과
    동일 기준을 쓰는 공개 헬퍼 — target_date처럼 LLM이 만들어내 형식이 보장되지
    않는 날짜 문자열을 파일 경로에 쓰기 전에 호출자(bot.py)가 미리 걸러낼 수
    있게 노출한다.
    """
    return bool(_DATE_RE.match(date_str))

def save_raw_chat_log(date_str: str, sender: str, text: str) -> None:
    """
    Appends raw conversation messages to Vault/raw/YYYY-MM-DD.md in real-time.
    """
    raw_dir = os.path.join(OBSIDIAN_VAULT_PATH, "raw")
    os.makedirs(raw_dir, exist_ok=True)
    
    file_path = os.path.join(raw_dir, f"{date_str}.md")
    time_str = datetime.now().strftime("%H:%M:%S")
    
    # Write header if new file
    is_new = not os.path.exists(file_path)
    with open(file_path, "a", encoding="utf-8") as f:
        if is_new:
            f.write(f"# {date_str} Raw Conversation Log\n\n")
        f.write(f"[{time_str}] [{sender.upper()}] {text}\n\n")

def save_daily_note(date_str: str, markdown_content: str) -> str:
    """
    Saves the generated markdown string to Vault/Daily Notes/YYYY-MM-DD.md.
    date_str는 파일 경로에 그대로 쓰이므로 read_daily_note와 동일하게 형식을
    검증한다 — bot.py의 소급 일기 갱신 경로는 LLM이 만들어낸 target_date를
    그대로 넘기므로, 여기서 막지 않으면 Daily Notes 밖에 파일이 쓰일 수 있다.
    """
    if not is_valid_date_str(date_str):
        raise ValueError(f"날짜 형식이 올바르지 않습니다 (YYYY-MM-DD 필요): {date_str}")

    daily_notes_dir = os.path.join(OBSIDIAN_VAULT_PATH, "Daily Notes")
    os.makedirs(daily_notes_dir, exist_ok=True)
    
    file_path = os.path.join(daily_notes_dir, f"{date_str}.md")
    with open(file_path, "w", encoding="utf-8") as f:
        f.write(markdown_content)

    return file_path


def read_daily_note(date_str: str) -> Optional[str]:
    """
    Vault/Daily Notes/{date_str}.md를 읽어서 반환한다. LLM이 tool call로 넘기는
    날짜 문자열이라 형식부터 검증한다 (YYYY-MM-DD 형태가 아니면 경로 조작 방지
    차원에서도 바로 거부). 파일이 없으면 None — "그 날짜엔 일기가 없다"와
    "형식이 잘못됐다"를 호출자가 구분할 수 있게 예외 대신 None을 쓴다.
    """
    if not is_valid_date_str(date_str):
        raise ValueError(f"날짜 형식이 올바르지 않습니다 (YYYY-MM-DD 필요): {date_str}")

    file_path = os.path.join(OBSIDIAN_VAULT_PATH, "Daily Notes", f"{date_str}.md")
    if not os.path.exists(file_path):
        return None
    with open(file_path, "r", encoding="utf-8") as f:
        return f.read()


def search_daily_notes(
    keyword: str,
    max_results: int = 20,
    max_per_note: int = 3,
    max_line_chars: int = 300,
) -> List[Dict[str, Any]]:
    """
    Daily Notes 전체를 키워드로 훑어 매칭된 줄을 최근 날짜부터 돌려준다.
    위키 내용 검색(wiki_reader.search_wiki_content)이 한 건도 못 찾았을 때만 쓰는
    폴백 — 위키는 새벽 compile 기준이라 오늘·어제 일이 아직 안 들어가 있고, 그
    구멍을 여기서 메운다 (조합/폴백 판단은 bot_tools._search_memory에 있다).

    파일명이 YYYY-MM-DD라 역순 정렬이 곧 최신순이다. 위키와 달리 여긴 날짜별 원본이라
    같은 내용이 여러 날에 반복되므로, 오래된 것부터 채워 상한을 소진하면 정작 사용자가
    궁금해하는 최근 기록이 잘려나간다.
    """
    if not keyword:
        return []

    needle = keyword.strip().lower()
    if not needle:
        return []

    daily_notes_dir = os.path.join(OBSIDIAN_VAULT_PATH, "Daily Notes")
    if not os.path.isdir(daily_notes_dir):
        return []

    results: List[Dict[str, Any]] = []
    for path in sorted(glob.glob(os.path.join(daily_notes_dir, "*.md")), reverse=True):
        date_str = os.path.basename(path)[:-3]
        if not is_valid_date_str(date_str):
            continue
        try:
            with open(path, "r", encoding="utf-8") as f:
                lines = f.read().splitlines()
        except OSError as e:
            logger.warning(f"[Daily Note] {path} 읽기 실패: {e}")
            continue

        note_hits = 0
        for line in lines:
            if needle not in line.lower():
                continue
            results.append({"date": date_str, "line": line.strip()[:max_line_chars]})
            note_hits += 1
            if note_hits >= max_per_note or len(results) >= max_results:
                break
        if len(results) >= max_results:
            break

    return results
