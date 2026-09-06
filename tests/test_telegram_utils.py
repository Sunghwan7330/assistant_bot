"""
send_long_message — bot.py의 reply_safely와 scheduler.py의 자정 일기 전송이
공유하는 "긴 텍스트를 안전하게 나눠 보내기" 핵심 로직. send_fn을 가짜로
바꿔서 실제 텔레그램 API 없이 청크 분할/파싱 실패 폴백/네트워크 재시도
세 갈래를 각각 검증한다.
"""
from unittest.mock import AsyncMock

import pytest
from telegram.error import BadRequest, NetworkError

from app import telegram_utils
from app.telegram_utils import send_long_message


async def test_send_long_message_splits_text_into_chunks():
    text = "가" * (telegram_utils.SAFE_CHUNK_LEN + 10)
    send_fn = AsyncMock()

    await send_long_message(send_fn, text)

    assert send_fn.await_count == 2
    first_chunk, first_parse_mode = send_fn.await_args_list[0].args
    assert len(first_chunk) == telegram_utils.SAFE_CHUNK_LEN
    assert first_parse_mode == "Markdown"


async def test_send_long_message_sends_short_text_as_single_chunk():
    send_fn = AsyncMock()

    await send_long_message(send_fn, "안녕하세요", parse_mode="Markdown")

    send_fn.assert_awaited_once_with("안녕하세요", "Markdown")


async def test_send_long_message_falls_back_to_plain_text_on_parse_failure():
    send_fn = AsyncMock(side_effect=[BadRequest("파싱 실패"), None])

    await send_long_message(send_fn, "안녕*하세요")

    assert send_fn.await_count == 2
    # 재전송은 parse_mode 없이(평문) 나가야 한다
    assert send_fn.await_args_list[1].args == ("안녕*하세요", None)


async def test_send_long_message_retries_after_network_error_then_succeeds(monkeypatch):
    monkeypatch.setattr(telegram_utils.asyncio, "sleep", AsyncMock())  # 재시도 대기 스킵
    send_fn = AsyncMock(side_effect=[NetworkError("연결 끊김"), None])

    await send_long_message(send_fn, "안녕하세요")

    assert send_fn.await_count == 2


async def test_send_long_message_raises_after_exhausting_network_retries(monkeypatch):
    monkeypatch.setattr(telegram_utils.asyncio, "sleep", AsyncMock())
    send_fn = AsyncMock(side_effect=NetworkError("연결 끊김"))

    with pytest.raises(NetworkError):
        await send_long_message(send_fn, "안녕하세요")

    assert send_fn.await_count == telegram_utils.NETWORK_RETRIES + 1
