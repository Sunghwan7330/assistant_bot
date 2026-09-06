"""
파일을 "읽다가 실패하면 경고만 남기고 넘어간다"는 이 봇 공통의 태도를 한 곳에 모은다.

이 봇이 읽는 파일은 대부분 남의 것이다 — 위키(별도 프로젝트 소유), compile 로그,
과거 일기. 그중 하나가 권한/인코딩 문제로 안 읽힌다고 해서 대화 전체나 검색 전체가
죽으면 안 되고, 그렇다고 조용히 삼켜도 안 된다. 그래서 호출부는 전부 "None이면 건너뛴다"
한 줄로 끝내고, 원인은 로그에 남긴다.
"""
import os
from typing import Optional

from app.logger import logger


def read_text_file(path: str, label: str) -> Optional[str]:
    """
    UTF-8 텍스트 파일을 읽어서 돌려준다. 파일이 없거나 읽지 못하면 None.

    label은 로그 접두어(예: "[Wiki]") — 어느 기능이 무엇을 못 읽었는지 로그만 보고
    알 수 있어야 해서 호출부가 정한다.
    """
    if not os.path.isfile(path):
        return None
    try:
        with open(path, "r", encoding="utf-8") as f:
            return f.read()
    except OSError as e:
        logger.warning(f"{label} {path} 읽기 실패: {e}")
        return None
