"""
bot_tools의 도구(read_daily_note / read_wiki_page / search_memory)를 Claude Code
CLI(`claude -p`)에 MCP stdio 서버로 노출한다. llm_providers.ClaudeCliProvider가
--mcp-config로 이 모듈을 `python -m app.mcp_tool_server`로 띄운다.

왜 필요한가: Gemini/Claude API provider는 tool_use 응답을 받을 때마다 같은
프로세스 안에서 bot_tools.execute_tool을 직접 부른다. CLI는 별도 프로세스라 그
콜백을 부를 방법이 없고, 대신 CLI 내장 Read/Grep을 열어주면 search_memory의
"위키 먼저, 0건이면 일기" 결정·경로 검증·[Tool] 로그가 전부 사라진다. 그래서
도구 정의(TOOL_SPECS)와 실행(execute_tool)은 그대로 두고 전달 통로만 MCP로 바꾼다.

`mcp` 패키지를 쓰지 않고 직접 구현한 이유: 필요한 건 initialize / tools/list /
tools/call / ping 네 개가 전부고, 줄 단위 JSON-RPC라 SDK 의존성(과 그 버전 추적)을
들일 만큼의 분량이 아니다.

stdout은 프로토콜 전용이다. 여기에 print 한 줄이라도 섞이면 CLI가 응답을 못
읽는다 — logger의 콘솔 핸들러는 stderr로 가므로 괜찮지만, 이 모듈에 print를
추가하지 말 것.
"""
import json
import logging
import logging.handlers
import os
import sys
from pathlib import Path
from typing import Any, Callable, Dict, Iterable, List, Optional

# 클라이언트가 protocolVersion을 안 보냈을 때 대답할 버전.
DEFAULT_PROTOCOL_VERSION = "2025-06-18"
SERVER_INFO = {"name": "telegram-assistant-bot-tools", "version": "1.0.0"}

Executor = Callable[[str, Dict[str, Any]], str]


def _result(msg_id: Any, result: Dict[str, Any]) -> Dict[str, Any]:
    return {"jsonrpc": "2.0", "id": msg_id, "result": result}


def _error(msg_id: Any, code: int, message: str) -> Dict[str, Any]:
    return {"jsonrpc": "2.0", "id": msg_id, "error": {"code": code, "message": message}}


def handle_message(msg: Dict[str, Any], specs: List[Dict[str, Any]], executor: Executor) -> Optional[Dict[str, Any]]:
    """JSON-RPC 메시지 하나를 처리한다. 알림(id 없음)이면 None — 응답하면 안 된다."""
    if "id" not in msg:
        return None
    msg_id = msg["id"]
    method = msg.get("method")
    params = msg.get("params") or {}

    if method == "initialize":
        return _result(msg_id, {
            "protocolVersion": params.get("protocolVersion") or DEFAULT_PROTOCOL_VERSION,
            "capabilities": {"tools": {"listChanged": False}},
            "serverInfo": SERVER_INFO,
        })
    if method == "ping":
        return _result(msg_id, {})
    if method == "tools/list":
        return _result(msg_id, {"tools": [
            {"name": t["name"], "description": t["description"], "inputSchema": t["parameters"]}
            for t in specs
        ]})
    if method == "tools/call":
        name = params.get("name")
        if name not in {t["name"] for t in specs}:
            return _result(msg_id, {"content": [{"type": "text", "text": f"알 수 없는 도구: {name}"}], "isError": True})
        try:
            text = executor(name, params.get("arguments") or {})
        except Exception as e:  # execute_tool은 안 던지지만, 여기서 죽으면 CLI 쪽 대화가 통째로 멈춘다
            return _result(msg_id, {"content": [{"type": "text", "text": f"도구 실행 실패: {e}"}], "isError": True})
        return _result(msg_id, {"content": [{"type": "text", "text": text}], "isError": False})
    return _error(msg_id, -32601, f"Method not found: {method}")


def serve(lines: Iterable[bytes], write: Callable[[bytes], None], specs: List[Dict[str, Any]], executor: Executor) -> None:
    """줄 단위 JSON-RPC 루프. 입력이 닫히면(CLI 종료) 끝난다."""
    for raw in lines:
        raw = raw.strip()
        if not raw:
            continue
        try:
            msg = json.loads(raw.decode("utf-8"))
        except (ValueError, UnicodeDecodeError) as e:
            response = _error(None, -32700, f"Parse error: {e}")
        else:
            response = handle_message(msg, specs, executor) if isinstance(msg, dict) else _error(None, -32600, "Invalid Request")
        if response is not None:
            # 인코딩을 로케일에 맡기지 않는다 — CLI가 띄운 환경에 LANG이 없을 수 있다.
            write(json.dumps(response, ensure_ascii=False).encode("utf-8") + b"\n")


def _use_plain_file_logging(logger: logging.Logger) -> None:
    """
    TimedRotatingFileHandler를 회전하지 않는 FileHandler(같은 파일, append)로 바꾼다.

    이 서버는 봇과 같은 app.log에 쓰는 별도 프로세스다. 회전 핸들러는 "마지막 수정
    시각 다음 자정"을 지났으면 첫 기록 때 회전하는데, 자정 직후 봇보다 이 서버가
    먼저 쓰면 이 서버가 app.log를 app.log.<어제>로 돌리고, 나중에 봇이 자기 회전을
    하면서 같은 이름이 이미 있다고 그걸 지운다 — 어제 하루치 로그가 통째로 사라진다.
    회전은 상주하는 봇 프로세스 하나만 한다.
    """
    for handler in list(logger.handlers):
        if isinstance(handler, logging.handlers.TimedRotatingFileHandler):
            logger.removeHandler(handler)
            handler.close()
            plain = logging.FileHandler(handler.baseFilename, encoding="utf-8")
            plain.setFormatter(handler.formatter)
            logger.addHandler(plain)


def main() -> None:
    # 경로 설정은 레포 루트 기준이라 cwd와 무관하지만, CLI가 띄워주는 빈 작업
    # 디렉토리에 뭔가 남지 않도록 레포 루트에서 돈다.
    os.chdir(Path(__file__).resolve().parent.parent)
    from app.logger import logger
    _use_plain_file_logging(logger)
    from app.bot_tools import TOOL_SPECS, execute_tool

    def write(data: bytes) -> None:
        sys.stdout.buffer.write(data)
        sys.stdout.buffer.flush()

    serve(sys.stdin.buffer, write, TOOL_SPECS, execute_tool)


if __name__ == "__main__":
    main()
