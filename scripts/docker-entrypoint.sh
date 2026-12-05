#!/usr/bin/env bash
# Толстый контейнер: anet-client (process) + uvicorn (foreground).
# Double VPN (WireGuard): при ANET_DOUBLE_VPN=1 и ANET_DOUBLE_VPN_AUTOSTART=1
# интерфейс поднимает lifespan приложения (нужны wireguard-tools, NET_ADMIN).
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

# LAN-доступ (0.0.0.0) сохраняем; без api_auth — предупреждение (обратная совместимость).
AUTH="${ANET_API_AUTH:-0}"
if [[ "$API_HOST" != "127.0.0.1" && "$API_HOST" != "localhost" ]]; then
  case "${AUTH,,}" in
    1|true|yes|on) ;;
    *)
      echo "warn: API слушает ${API_HOST}:${API_PORT} без ANET_API_AUTH — включите api_auth для недоверенной сети (LAN ok для доверенной)" >&2
      ;;
  esac
fi

cd /opt/anet-switcher
exec python -m uvicorn main:app --host "$API_HOST" --port "$API_PORT" --workers 1
