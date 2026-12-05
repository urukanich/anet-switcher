#!/usr/bin/env bash
# Управление anet-client без systemd (Docker / client_runtime=process).
# Использование: anet-client-supervise.sh {start|stop|restart|status}
set -euo pipefail

INSTALL_DIR="${ANET_CLIENT_INSTALL_DIR:-/opt/anet-client}"
BIN_NAME="${ANET_CLIENT_BINARY:-anet-client}"
PID_FILE="${ANET_CLIENT_PID_FILE:-/var/run/anet-client.pid}"
CLIENT_TOML="${ANET_CLIENT_TOML:-${INSTALL_DIR}/client.toml}"
WORKDIR="$(dirname "$CLIENT_TOML")"
BINARY="${INSTALL_DIR}/${BIN_NAME}"
LOG_FILE="${WORKDIR}/anet-client.process.log"

_is_running() {
  if [[ ! -f "$PID_FILE" ]]; then
    return 1
  fi
  local pid
  pid="$(tr -d ' \n' <"$PID_FILE" || true)"
  [[ -n "$pid" ]] && kill -0 "$pid" 2>/dev/null
}

cmd_start() {
  if _is_running; then
    echo "already running"
    return 0
  fi
  if [[ ! -x "$BINARY" && ! -f "$BINARY" ]]; then
    echo "binary missing: $BINARY" >&2
    return 1
  fi
  mkdir -p "$(dirname "$PID_FILE")" "$WORKDIR"
  chmod +x "$BINARY" 2>/dev/null || true
  (
    cd "$WORKDIR"
    nohup "$BINARY" >>"$LOG_FILE" 2>&1 &
    echo $! >"$PID_FILE"
  )
  sleep 0.3
  if _is_running; then
    echo "started"
    return 0
  fi
  echo "failed to start; see $LOG_FILE" >&2
  return 1
}

cmd_stop() {
  if ! _is_running; then
    rm -f "$PID_FILE"
    echo "already stopped"
    return 0
  fi
  local pid
  pid="$(tr -d ' \n' <"$PID_FILE")"
  kill -TERM "$pid" 2>/dev/null || true
  for _ in $(seq 1 50); do
    if ! kill -0 "$pid" 2>/dev/null; then
      rm -f "$PID_FILE"
      echo "stopped"
      return 0
    fi
    sleep 0.2
  done
  kill -KILL "$pid" 2>/dev/null || true
  rm -f "$PID_FILE"
  echo "killed"
}

cmd_restart() {
  cmd_stop || true
  cmd_start
}

cmd_status() {
  if _is_running; then
    echo "running pid=$(tr -d ' \n' <"$PID_FILE")"
    return 0
  fi
  echo "stopped"
  return 1
}

case "${1:-}" in
  start) cmd_start ;;
  stop) cmd_stop ;;
  restart) cmd_restart ;;
  status) cmd_status ;;
  *)
    echo "usage: $0 {start|stop|restart|status}" >&2
    exit 2
    ;;
esac
