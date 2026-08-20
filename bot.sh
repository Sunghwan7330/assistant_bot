#!/bin/bash
# 봇 start / stop / restart / status
set -uo pipefail

DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
PID_FILE="$DIR/.bot.pid"
OUT_LOG="$DIR/logs/bot.out"
PYTHON_BIN="${PYTHON_BIN:-$DIR/venv/bin/python}"
ENTRYPOINT="$DIR/main.py"

# PID 재사용(예전 봇 프로세스가 죽은 뒤 그 PID를 무관한 다른 프로세스가 물려받은 경우)을
# 걸러내기 위해, 살아있다는 것만으로는 부족하고 실제 커맨드라인이 이 봇의 엔트리포인트
# 절대경로를 포함하는지까지 확인한다.
pid_matches_bot() {
    local pid="$1" cmdline
    if [ -r "/proc/$pid/cmdline" ]; then
        cmdline=$(tr '\0' ' ' < "/proc/$pid/cmdline" 2>/dev/null)
    else
        cmdline=$(ps -p "$pid" -o args= 2>/dev/null)
    fi
    [[ "$cmdline" == *"$ENTRYPOINT"* ]]
}

is_running() {
    [ -f "$PID_FILE" ] || return 1
    local pid
    pid=$(cat "$PID_FILE")
    kill -0 "$pid" 2>/dev/null || return 1
    pid_matches_bot "$pid"
}

do_start() {
    mkdir -p "$DIR/logs"

    if [ ! -x "$PYTHON_BIN" ]; then
        echo "python 실행 파일을 찾을 수 없습니다: $PYTHON_BIN"
        echo "PYTHON_BIN 환경변수로 경로를 지정하세요. 예: PYTHON_BIN=/path/to/python $0 start"
        return 1
    fi

    if is_running; then
        echo "이미 실행 중입니다 (PID: $(cat "$PID_FILE"))"
        return 0
    fi

    nohup "$PYTHON_BIN" "$ENTRYPOINT" >> "$OUT_LOG" 2>&1 &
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
    if [ ! -f "$PID_FILE" ]; then
        echo "실행 중인 봇이 없습니다."
        return 0
    fi

    local pid
    pid=$(cat "$PID_FILE")

    if ! kill -0 "$pid" 2>/dev/null; then
        echo "PID 파일에 기록된 프로세스($pid)가 이미 종료되어 있습니다."
        rm -f "$PID_FILE"
        return 0
    fi

    if ! pid_matches_bot "$pid"; then
        echo "PID $pid 는 살아있지만 이 봇 프로세스가 아닙니다 (PID가 재사용된 것으로 보임). 종료하지 않고 건너뜁니다."
        rm -f "$PID_FILE"
        return 1
    fi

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
    if [ ! -f "$PID_FILE" ]; then
        echo "중지됨"
        return 0
    fi

    local pid
    pid=$(cat "$PID_FILE")

    if ! kill -0 "$pid" 2>/dev/null; then
        echo "중지됨 (PID 파일에 남은 $pid 는 이미 종료된 프로세스)"
    elif pid_matches_bot "$pid"; then
        echo "실행 중 (PID: $pid)"
    else
        echo "PID 파일은 있으나 $pid 는 다른 프로세스입니다 (PID 재사용 의심)"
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
