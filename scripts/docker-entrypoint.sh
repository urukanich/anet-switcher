#!/usr/bin/env bash
# Толстый контейнер: anet-client (process) + uvicorn (foreground).
set -euo pipefail

export ANET_CLIENT_RUNTIME="${ANET_CLIENT_RUNTIME:-process}"
export ANET_CLIENT_INSTALL_DIR="${ANET_CLIENT_INSTALL_DIR:-/opt/anet-client}"
export ANET_CLIENT_TOML="${ANET_CLIENT_TOML:-/opt/anet-client/client.toml}"
export ANET_CLIENT_PID_FILE="${ANET_CLIENT_PID_FILE:-/var/run/anet-client.pid}"
export ANET_SWITCHER_CONFIG="${ANET_SWITCHER_CONFIG:-/opt/anet-client/switcher.toml}"

mkdir -p /var/run /opt/anet-client /var/lib/anet-switcher

if [[ -x /opt/anet-switcher/scripts/anet-client-supervise.sh ]]; then
  /opt/anet-switcher/scripts/anet-client-supervise.sh start || \
    echo "warn: anet-client start failed (нет бинарника/конфига?) — API всё равно поднимется" >&2
fi

API_HOST="${ANET_SWITCHER_API_HOST:-0.0.0.0}"
API_PORT="${ANET_SWITCHER_API_PORT:-8765}"

cd /opt/anet-switcher
exec python -m uvicorn main:app --host "$API_HOST" --port "$API_PORT" --workers 1
