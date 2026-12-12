#!/usr/bin/env bash
# Миграция локального anet-switcher + anet-client (systemd) → Docker fat-container (bridge).
# Запускать на хосте свитчера от root. Remote ANet-ноды не трогает.
# Compose без network_mode: host — TUN/wg0 только в контейнере; порты publish.
set -euo pipefail

ROOT="${ANET_SWITCHER_ROOT:-/opt/anet-switcher}"
CLIENT_DIR="${ANET_CLIENT_DIR:-/opt/anet-client}"
CFG="${ANET_SWITCHER_CONFIG_FILE:-$ROOT/switcher.toml}"

log() { echo "[migrate] $*"; }

if [[ "${EUID:-0}" -ne 0 ]]; then
  echo "Нужен root" >&2
  exit 1
fi

cd "$ROOT"

log "install docker compose plugin if needed"
export DEBIAN_FRONTEND=noninteractive
if ! docker compose version >/dev/null 2>&1; then
  apt-get update -qq
  apt-get install -y -qq docker-compose-v2
fi
docker compose version

TS=$(date +%Y%m%d-%H%M%S)
BK="/root/anet-migrate-backup-$TS"
log "backup → $BK"
mkdir -p "$BK"
cp -a "$CFG" "$BK/" 2>/dev/null || true
cp -a "$CLIENT_DIR/client.toml" "$CLIENT_DIR/anet.tag" "$BK/" 2>/dev/null || true
cp -a "$ROOT/anet-switcher-state.json" "$BK/" 2>/dev/null || true
cp -a /var/lib/anet-switcher "$BK/var-lib-anet-switcher" 2>/dev/null || true
cp -a /etc/systemd/system/anet-switcher.service "$BK/" 2>/dev/null || true
cp -a /etc/systemd/system/anet-client.service "$BK/" 2>/dev/null || true

log "patch switcher.toml for client_runtime=process"
cp -a "$CFG" "${CFG}.pre-docker"
python3 - "$CFG" <<'PY'
import re, sys
from pathlib import Path
p = Path(sys.argv[1])
text = p.read_text(encoding="utf-8")
if re.search(r"(?m)^client_runtime\s*=", text):
    text = re.sub(r"(?m)^client_runtime\s*=.*$", 'client_runtime = "process"', text)
else:
    text = text.rstrip() + '\n\n# Docker fat-container\nclient_runtime = "process"\nanet_client_pid_file = "/var/run/anet-client.pid"\n'
if "state_persistence_path" not in text:
    text = text.rstrip() + '\nstate_persistence_path = "/var/lib/anet-switcher/state.json"\n'
p.write_text(text, encoding="utf-8")
print("patched", p)
PY

mkdir -p /var/lib/anet-switcher
if [[ -f "$ROOT/anet-switcher-state.json" && ! -f /var/lib/anet-switcher/state.json ]]; then
  cp -a "$ROOT/anet-switcher-state.json" /var/lib/anet-switcher/state.json
fi
# контейнер по умолчанию читает /opt/anet-client/switcher.toml
cp -a "$CFG" "$CLIENT_DIR/switcher.toml"

log "write docker-compose.override.yml (host paths + ssh key)"
cat > "$ROOT/docker-compose.override.yml" <<'YAML'
# Host migration override: keep existing /opt/anet-client + state + SSH key.
services:
  anet-switcher:
    volumes:
      - /opt/anet-client:/opt/anet-client
      - /var/lib/anet-switcher:/var/lib/anet-switcher
      - /root/.ssh:/root/.ssh:ro
      - /etc/anet-switcher:/etc/anet-switcher:ro
    environment:
      ANET_CLIENT_RUNTIME: process
      ANET_SWITCHER_CONFIG: /opt/anet-client/switcher.toml
      ANET_CLIENT_TOML: /opt/anet-client/client.toml
      ANET_SWITCHER_API_HOST: "0.0.0.0"
      ANET_SWITCHER_API_PORT: "8765"
      ANET_STATE_FILE: /var/lib/anet-switcher/state.json
      ANET_SERVER_CONFIG_DB: /var/lib/anet-switcher/anet-server-config.sqlite
YAML

log "build image (may take several minutes)"
docker compose build

log "stop/disable systemd units"
systemctl stop anet-switcher.service || true
systemctl stop anet-client.service || true
systemctl disable anet-switcher.service || true
systemctl disable anet-client.service || true

if systemctl is-active --quiet wg-quick@wg0 2>/dev/null || ip -br link show wg0 >/dev/null 2>&1; then
  log "WARN: на хосте есть wg0 / wg-quick@wg0 — для bridge Double VPN отключите host WG:"
  log "  systemctl disable --now wg-quick@wg0   # иначе конфликт портов / путаница Endpoint"
fi

log "start container (bridge + published 8765 / WG UDP)"
docker compose up -d

sleep 3
log "status"
docker compose ps
curl -fsS http://127.0.0.1:8765/health || true
echo
curl -fsS http://127.0.0.1:8765/status | python3 -c 'import sys,json; d=json.load(sys.stdin); print({k:d.get(k) for k in ["current_server","anet_ok","egress_ok","egress_ip","client_runtime","double_vpn_enabled","last_error"]})' || true
docker exec anet-switcher ip -br link show anet-client 2>/dev/null || docker exec anet-switcher ip -br link | grep -i anet || true

log "done. backup=$BK"
log "Double VPN Endpoint в .conf = IP/DNS этого хоста + published UDP (см. docker-compose.yml)."
log "rollback: docker compose down; systemctl enable --now anet-client anet-switcher"
