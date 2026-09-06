"""
텔레그램으로 긴 텍스트를 안전하게 보내는 공용 헬퍼.

이전엔 "길이 넘으면 자르고, 파싱 실패하면 평문 재시도하고, 네트워크 끊기면
재시도한다"는 로직이 bot.py(handle_message의 reply_safely)와
bot.py(make_daily_note_command의 자체 truncate)와 scheduler.py(자정 일기
전송)에 각자 따로, 서로 다른 완성도로 구현돼 있었다 — reply_safely만 세
가지(길이/파싱/네트워크)를 다 막아줬고 나머지 둘은 아무 보호도 없이 그냥
`text[:3900] + "..."`로 뒷부분을 통째로 버렸다. 여기 하나로 합쳐서 세
호출부(handle_message, make_daily_note_command, 자정 일기 job) 모두 같은
보호를 받게 한다.

Message.reply_text(text, parse_mode=...)와 Bot.send_message(chat_id=...,
text=..., parse_mode=...)는 시그니처가 달라서 함수 하나로 감쌀 수 없으므로,
호출자가 "청크 하나를 이 parse_mode로 보내라"만 아는 콜백(send_fn)을
넘기게 했다 — 그러면 이 모듈은 텔레그램 API를 몰라도 되고, 어느 쪽 호출부든
그대로 재사용된다.
"""
import asyncio
from typing import Awaitable, Callable, Optional

from telegram.error import BadRequest, NetworkError, TimedOut

from app.logger import logger

SAFE_CHUNK_LEN = 4000  # 실제 한도(4096)보다 여유를 둔 분할 기준
NETWORK_RETRIES = 2    # 네트워크 단절 시 추가 재시도 횟수 (최초 시도 제외)
NETWORK_RETRY_DELAY_SEC = 2

# 청크 하나를 지정된 parse_mode로 보내는 콜백. parse_mode가 None이면 평문.
SendFn = Callable[[str, Optional[str]], Awaitable[None]]


async def send_long_message(send_fn: SendFn, text: str, parse_mode: Optional[str] = "Markdown") -> None:
    """
    text를 SAFE_CHUNK_LEN 단위로 나눠 send_fn으로 순서대로 보낸다. 청크별로:
    (1) BadRequest(마크다운 파싱 실패)면 같은 청크를 parse_mode 없이 평문 재전송,
    (2) NetworkError/TimedOut(일시적 네트워크 단절)이면 NETWORK_RETRY_DELAY_SEC초
        간격으로 최대 NETWORK_RETRIES회 재시도하고, 그래도 안 되면 예외를 올린다
        (호출자의 바깥 예외 처리에서 알림이 나가도록).
    """
    chunks = [text[i:i + SAFE_CHUNK_LEN] for i in range(0, len(text), SAFE_CHUNK_LEN)] or [text]
    for chunk in chunks:
        for attempt in range(NETWORK_RETRIES + 1):
            try:
                await send_fn(chunk, parse_mode)
                break
            except BadRequest as e:
                logger.warning(f"[Markdown 파싱 실패, 평문으로 재전송]: {e}")
                await send_fn(chunk, None)
                break
            except (NetworkError, TimedOut) as e:
                if attempt < NETWORK_RETRIES:
                    logger.warning(f"[전송 중 네트워크 오류, {NETWORK_RETRY_DELAY_SEC}초 후 재시도 {attempt + 1}/{NETWORK_RETRIES}]: {e}")
                    await asyncio.sleep(NETWORK_RETRY_DELAY_SEC)
                else:
                    logger.error(f"[전송 재시도 소진, 이번 메시지 전달 실패]: {e}")
                    raise
