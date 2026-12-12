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

LISTEN_PORT="$(python3 - "$CLIENT_DIR/switcher.toml" <<'PY'
import sys
from pathlib import Path
p = Path(sys.argv[1])
port = 51820
if p.is_file():
    try:
        import tomllib
    except ImportError:
        import tomli as tomllib
    data = tomllib.loads(p.read_text(encoding="utf-8"))
    try:
        port = int(data.get("double_vpn_listen_port") or 51820)
    except (TypeError, ValueError):
        port = 51820
print(port)
PY
)"
ALT_PORTS="$(python3 - "$CLIENT_DIR/switcher.toml" <<'PY'
import sys
from pathlib import Path
p = Path(sys.argv[1])
raw = "443"
if p.is_file():
    try:
        import tomllib
    except ImportError:
        import tomli as tomllib
    data = tomllib.loads(p.read_text(encoding="utf-8"))
    if "double_vpn_alt_ports" in data and data.get("double_vpn_alt_ports") is not None:
        val = data.get("double_vpn_alt_ports")
        raw = ",".join(str(x) for x in val) if isinstance(val, list) else str(val)
print(raw)
PY
)"

log "write .env + docker-compose.override.yml (host paths, listen ${LISTEN_PORT})"
{
  echo "ANET_SWITCHER_API_PORT=8765"
  echo "ANET_DOUBLE_VPN_PORT=${LISTEN_PORT}"
} > "$ROOT/.env"

PORT_LINES="      - \"8765:8765\"
      - \"${LISTEN_PORT}:${LISTEN_PORT}/udp\""
IFS=',' read -r -a ALT_ARR <<< "$ALT_PORTS"
for alt in "${ALT_ARR[@]}"; do
  alt="$(echo "$alt" | tr -d '[:space:]')"
  [[ -z "$alt" || "$alt" == "$LISTEN_PORT" ]] && continue
  PORT_LINES="${PORT_LINES}
      - \"${alt}:${alt}/udp\""
done

cat > "$ROOT/docker-compose.override.yml" <<YAML
# Host migration override: keep existing /opt/anet-client + state + SSH key.
# ports: !override — не склеивать с базовым publish (иначе остаётся лишний 51820).
services:
  anet-switcher:
    volumes:
      - /opt/anet-client:/opt/anet-client
      - /var/lib/anet-switcher:/var/lib/anet-switcher
      - /root/.ssh:/root/.ssh:ro
      - /etc/anet-switcher:/etc/anet-switcher:ro
      - /etc/wireguard:/etc/wireguard:ro
    ports: !override
${PORT_LINES}
    environment:
      ANET_CLIENT_RUNTIME: process
      ANET_SWITCHER_CONFIG: /opt/anet-client/switcher.toml
      ANET_CLIENT_TOML: /opt/anet-client/client.toml
      ANET_SWITCHER_API_HOST: "0.0.0.0"
      ANET_SWITCHER_API_PORT: "8765"
      ANET_STATE_FILE: /var/lib/anet-switcher/state.json
      ANET_SERVER_CONFIG_DB: /var/lib/anet-switcher/anet-server-config.sqlite
      ANET_DOUBLE_VPN_PORT: "${LISTEN_PORT}"
      ANET_PROBE_VIA_IFACE: "eth0"
      ANET_DOUBLE_VPN_LAN_IFACE: "eth0"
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
HOST_IP="$(python3 - "$CLIENT_DIR/switcher.toml" <<'PY'
import sys
from pathlib import Path
p = Path(sys.argv[1])
host = ""
if p.is_file():
    try:
        import tomllib
    except ImportError:
        import tomli as tomllib
    ep = str(tomllib.loads(p.read_text(encoding="utf-8")).get("double_vpn_endpoint") or "")
    host = ep.rsplit(":", 1)[0].strip()
print(host)
PY
)"
if [[ -n "$HOST_IP" ]]; then
  log "LAN health http://${HOST_IP}:8765/health"
  curl -fsS --connect-timeout 5 "http://${HOST_IP}:8765/health" || log "WARN: LAN API пока недоступен (проверьте docker_lan_routing после подъёма ANet)"
  echo
fi
curl -fsS http://127.0.0.1:8765/status | python3 -c 'import sys,json; d=json.load(sys.stdin); print({k:d.get(k) for k in ["current_server","anet_ok","egress_ok","egress_ip","client_runtime","double_vpn_enabled","last_error"]}); print("docker_lan", d.get("docker_lan_routing"))' || true
docker exec anet-switcher ip -br link show anet-client 2>/dev/null || docker exec anet-switcher ip -br link | grep -i anet || true

log "done. backup=$BK"
log "Double VPN Endpoint в .conf = IP/DNS этого хоста + published UDP (см. docker-compose.yml)."
log "rollback: docker compose down; systemctl enable --now anet-client anet-switcher"
