#!/bin/bash
# 봇 start / stop / restart / status
set -uo pipefail

DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
PID_FILE="$DIR/.bot.pid"
OUT_LOG="$DIR/logs/bot.out"

is_running() {
    [ -f "$PID_FILE" ] && kill -0 "$(cat "$PID_FILE")" 2>/dev/null
}

do_start() {
    mkdir -p "$DIR/logs"

    if is_running; then
        echo "이미 실행 중입니다 (PID: $(cat "$PID_FILE"))"
        return 0
    fi

    nohup "$DIR/venv/bin/python" "$DIR/main.py" >> "$OUT_LOG" 2>&1 &
    echo $! > "$PID_FILE"

    sleep 1
    if is_running; then
        echo "봇 시작됨 (PID: $(cat "$PID_FILE"))"
        echo "로그 확인: tail -f $OUT_LOG"
    else
        echo "봇 시작 실패. 로그 확인: tail -50 $OUT_LOG"
        rm -f "$PID_FILE"
        return 1
    fi
}

do_stop() {
    if ! is_running; then
        echo "실행 중인 봇이 없습니다."
        rm -f "$PID_FILE"
        return 0
    fi

    local pid
    pid=$(cat "$PID_FILE")
    kill "$pid"

    for _ in $(seq 1 10); do
        if ! kill -0 "$pid" 2>/dev/null; then
            echo "봇 정상 종료됨 (PID: $pid)"
            rm -f "$PID_FILE"
            return 0
        fi
        sleep 1
    done

    echo "정상 종료가 안 돼서 강제 종료합니다 (PID: $pid)"
    kill -9 "$pid" 2>/dev/null || true
    rm -f "$PID_FILE"
}

do_status() {
    if is_running; then
        echo "실행 중 (PID: $(cat "$PID_FILE"))"
    else
        echo "중지됨"
    fi
}

case "${1:-}" in
    start)   do_start ;;
    stop)    do_stop ;;
    restart) do_stop && do_start ;;
    status)  do_status ;;
    *)
        echo "사용법: $0 {start|stop|restart|status}"
        exit 1
        ;;
esac
