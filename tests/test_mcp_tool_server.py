import json
import logging
import logging.handlers
import os
import subprocess
import sys

from app import mcp_tool_server
from app.config import PROJECT_ROOT
from app.mcp_tool_server import handle_message, serve

_SPECS = [{"name": "read_daily_note", "description": "일기 읽기",
           "parameters": {"type": "object", "properties": {"date": {"type": "string"}}}}]


def _executor(name, args):
    return f"{name}:{args.get('date')}"


def test_initialize_echoes_client_protocol_version():
    response = handle_message({"jsonrpc": "2.0", "id": 1, "method": "initialize",
                               "params": {"protocolVersion": "2099-01-01"}}, _SPECS, _executor)
    assert response["result"]["protocolVersion"] == "2099-01-01"
    assert "tools" in response["result"]["capabilities"]


def test_notifications_get_no_response():
    assert handle_message({"jsonrpc": "2.0", "method": "notifications/initialized"}, _SPECS, _executor) is None


def test_tools_list_exposes_tool_specs_as_input_schema():
    response = handle_message({"jsonrpc": "2.0", "id": 2, "method": "tools/list"}, _SPECS, _executor)
    (tool,) = response["result"]["tools"]
    assert tool["name"] == "read_daily_note"
    assert tool["inputSchema"] == _SPECS[0]["parameters"]


def test_tools_call_runs_executor():
    response = handle_message({"jsonrpc": "2.0", "id": 3, "method": "tools/call",
                               "params": {"name": "read_daily_note", "arguments": {"date": "2026-08-15"}}},
                              _SPECS, _executor)
    assert response["result"] == {"content": [{"type": "text", "text": "read_daily_note:2026-08-15"}], "isError": False}


def test_tools_call_unknown_tool_or_executor_failure_is_tool_error_not_crash():
    unknown = handle_message({"jsonrpc": "2.0", "id": 4, "method": "tools/call",
                              "params": {"name": "rm_rf", "arguments": {}}}, _SPECS, _executor)
    assert unknown["result"]["isError"] is True

    def boom(name, args):
        raise RuntimeError("터짐")
    failed = handle_message({"jsonrpc": "2.0", "id": 5, "method": "tools/call",
                             "params": {"name": "read_daily_note", "arguments": {}}}, _SPECS, boom)
    assert failed["result"]["isError"] is True


def test_unknown_method_is_jsonrpc_error():
    response = handle_message({"jsonrpc": "2.0", "id": 6, "method": "resources/list"}, _SPECS, _executor)
    assert response["error"]["code"] == -32601


def test_serve_skips_blank_lines_and_reports_parse_errors():
    out = []
    serve([b"\n", b"{broken", b'{"jsonrpc":"2.0","id":7,"method":"ping"}\n'], out.append, _SPECS, _executor)
    responses = [json.loads(line) for line in out]
    assert responses[0]["error"]["code"] == -32700
    assert responses[1] == {"jsonrpc": "2.0", "id": 7, "result": {}}


def test_plain_file_logging_replaces_rotating_handler(tmp_path):
    # 봇과 같은 app.log를 쓰는 별도 프로세스가 회전까지 하면 봇의 회전과 겹쳐
    # 하루치 로그가 지워질 수 있다.
    test_logger = logging.getLogger("mcp_test_logger")
    rotating = logging.handlers.TimedRotatingFileHandler(tmp_path / "app.log", when="midnight", encoding="utf-8")
    test_logger.addHandler(rotating)
    try:
        mcp_tool_server._use_plain_file_logging(test_logger)
        file_handlers = [h for h in test_logger.handlers if isinstance(h, logging.FileHandler)]
        assert len(file_handlers) == 1
        assert not isinstance(file_handlers[0], logging.handlers.TimedRotatingFileHandler)
        assert file_handlers[0].baseFilename == str(tmp_path / "app.log")
    finally:
        for h in list(test_logger.handlers):
            test_logger.removeHandler(h)
            h.close()


def test_server_process_speaks_clean_jsonrpc_on_stdout(tmp_path):
    # 실제로 `python -m app.mcp_tool_server`를 띄운다 — import 중 무언가가 stdout에
    # 한 줄이라도 찍으면 CLI가 응답을 못 읽는데, 그건 이렇게만 잡힌다.
    requests = [
        {"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {"protocolVersion": "2025-06-18"}},
        {"jsonrpc": "2.0", "method": "notifications/initialized"},
        {"jsonrpc": "2.0", "id": 2, "method": "tools/list"},
        {"jsonrpc": "2.0", "id": 3, "method": "tools/call",
         "params": {"name": "read_daily_note", "arguments": {"date": "1999-01-01"}}},
    ]
    env = {**os.environ, "PYTHONPATH": str(PROJECT_ROOT)}
    proc = subprocess.run(
        [sys.executable, "-m", "app.mcp_tool_server"],
        input="".join(json.dumps(r) + "\n" for r in requests).encode("utf-8"),
        capture_output=True, env=env, cwd=tmp_path, timeout=30,
    )
    assert proc.returncode == 0, proc.stderr.decode("utf-8", "replace")
    responses = [json.loads(line) for line in proc.stdout.decode("utf-8").splitlines()]
    assert [r["id"] for r in responses] == [1, 2, 3]
    assert {t["name"] for t in responses[1]["result"]["tools"]} == {"read_daily_note", "read_wiki_page", "search_memory", "grep_records", "read_record", "list_records"}
    assert responses[2]["result"]["isError"] is False
    assert responses[2]["result"]["content"][0]["type"] == "text"
