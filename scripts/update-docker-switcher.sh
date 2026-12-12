#!/usr/bin/env bash
# Обновление fat-container свитчера на хосте: релизный тег → compose build/up.
# Не трогает /opt/anet-client, state и docker-compose.override.yml.
# POST /updates/apply обновляет только бинарники ANet, не этот образ.
set -euo pipefail

ROOT="${ANET_SWITCHER_ROOT:-/opt/anet-switcher}"
CLIENT_DIR="${ANET_CLIENT_DIR:-/opt/anet-client}"
TAG="${1:-}"

log() { echo "[update] $*"; }

if [[ "${EUID:-0}" -ne 0 ]]; then
  echo "Нужен root" >&2
  exit 1
fi
if [[ -z "$TAG" ]]; then
  echo "usage: $0 vX.Y.Z" >&2
  exit 2
fi

cd "$ROOT"
if [[ ! -f docker-compose.yml ]]; then
  echo "нет docker-compose.yml в $ROOT" >&2
  exit 1
fi

TS=$(date +%Y%m%d-%H%M%S)
BK="/root/anet-switcher-update-$TS"
log "backup → $BK"
mkdir -p "$BK"
cp -a docker-compose.yml docker-compose.override.yml .env "$BK/" 2>/dev/null || true
cp -a "$CLIENT_DIR/switcher.toml" "$CLIENT_DIR/client.toml" "$CLIENT_DIR/anet.tag" "$BK/" 2>/dev/null || true
cp -a /var/lib/anet-switcher "$BK/var-lib-anet-switcher" 2>/dev/null || true

if [[ -d .git ]]; then
  log "git fetch + checkout $TAG"
  git fetch --tags origin
  git checkout -f "$TAG"
else
  echo "ожидается git-дерево в $ROOT (checkout релизного тега)" >&2
  exit 1
fi
git describe --tags --always

if [[ -f docker-compose.override.yml ]] && grep -qE '^[[:space:]]+ports:' docker-compose.override.yml; then
  if ! grep -q 'ports: !override' docker-compose.override.yml; then
    log "WARN: override.ports без !override — compose склеит publish с базовым 51820"
    log "      замените на ports: !override и перечислите только нужные порты"
  fi
fi

log "build"
docker compose build

log "recreate"
docker compose up -d

sleep 4
log "localhost health"
curl -fsS --connect-timeout 5 http://127.0.0.1:8765/health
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

# ANet /1 появляется не сразу: ждём tunnel, затем LAN health.
for _ in $(seq 1 24); do
  if docker exec anet-switcher ip -4 route 2>/dev/null | grep -q '0.0.0.0/1'; then
    break
  fi
  sleep 5
done

if [[ -n "$HOST_IP" ]]; then
  log "LAN health http://${HOST_IP}:8765/health"
  if ! curl -fsS --connect-timeout 5 "http://${HOST_IP}:8765/health"; then
    echo
    echo "LAN API недоступен после обновления" >&2
    docker exec anet-switcher ip -4 route || true
    curl -fsS http://127.0.0.1:8765/status || true
    exit 1
  fi
  echo
fi

curl -fsS http://127.0.0.1:8765/status | python3 -c 'import sys,json; d=json.load(sys.stdin); print({k:d.get(k) for k in ["current_server","anet_ok","egress_ok","egress_ip","double_vpn_enabled","last_error"]}); print("docker_lan", d.get("docker_lan_routing"))'

log "host ifaces (не должно быть wg0/anet-client)"
ip -br link
log "done. backup=$BK describe=$(git describe --tags --always)"
