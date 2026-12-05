#!/usr/bin/env bash
# Local dev server helper.
#   scripts/dev.sh start | stop | restart | status | log
# Stops only the Sahayak server (matched by this project's venv path), never
# other uvicorn processes that may belong to other projects.
set -u
cd "$(dirname "$0")/.."
PORT=${PORT:-8080}
LOG=${LOG:-/tmp/sahayak-live.log}

mine() { pgrep -f "sahayak/.venv/bin/python.*uvicorn app.main" 2>/dev/null; }

start() {
  if [ -n "$(mine)" ]; then echo "already running (pid $(mine | tr '\n' ' '))"; return 0; fi
  nohup .venv/bin/uvicorn app.main:app --host 127.0.0.1 --port "$PORT" >> "$LOG" 2>&1 &
  for _ in $(seq 1 20); do
    sleep 0.5
    if curl -s --max-time 2 "http://127.0.0.1:$PORT/api/health" | grep -q ok; then
      echo "started (pid $(mine | tr '\n' ' ')) on http://127.0.0.1:$PORT  log: $LOG"
      return 0
    fi
  done
  echo "did not answer on port $PORT, last log lines:"; tail -n 15 "$LOG"; return 1
}

stop() {
  pids=$(mine)
  if [ -z "$pids" ]; then echo "not running"; return 0; fi
  kill $pids 2>/dev/null
  for _ in $(seq 1 20); do [ -z "$(mine)" ] && break; sleep 0.5; done
  [ -n "$(mine)" ] && kill -9 $(mine) 2>/dev/null
  echo "stopped"
}

case "${1:-status}" in
  start) start ;;
  stop) stop ;;
  restart) stop; start ;;
  status) if [ -n "$(mine)" ]; then echo "running (pid $(mine | tr '\n' ' '))"; else echo "not running"; fi ;;
  log) tail -n 40 -f "$LOG" ;;
  *) echo "usage: $0 start|stop|restart|status|log"; exit 1 ;;
esac
