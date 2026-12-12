#!/usr/bin/env bash
# Обновление fat-container свитчера на хосте: релизный тег → compose build/up.
# Не трогает /opt/anet-client, state и docker-compose.override.yml (кроме ports: !override).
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

# Sync listen port / alt ports из switcher.toml → .env (publish должен совпадать с TOML).
SYNC="$(python3 - "$CLIENT_DIR/switcher.toml" <<'PY'
import sys
from pathlib import Path

p = Path(sys.argv[1])
listen = 51820
alts: list[str] = []
if p.is_file():
    try:
        import tomllib
    except ImportError:
        import tomli as tomllib
    data = tomllib.loads(p.read_text(encoding="utf-8"))
    try:
        listen = int(data.get("double_vpn_listen_port") or 51820)
    except (TypeError, ValueError):
        listen = 51820
    raw = data.get("double_vpn_alt_ports", "443")
    if raw is None or raw == "":
        raw = []
    if isinstance(raw, int):
        vals = [raw]
    elif isinstance(raw, list):
        vals = raw
    else:
        vals = str(raw).replace(";", ",").split(",")
    for v in vals:
        try:
            n = int(str(v).strip())
        except ValueError:
            continue
        if 1 <= n <= 65535 and n != listen:
            alts.append(str(n))
print(f"{listen};{','.join(alts)}")
PY
)"
LISTEN_PORT="${SYNC%%;*}"
ALT_PORTS="${SYNC#*;}"
API_PORT="${ANET_SWITCHER_API_PORT:-8765}"

ENV_FILE="$ROOT/.env"
touch "$ENV_FILE"
# Обновить/добавить ключи publish.
python3 - "$ENV_FILE" "$API_PORT" "$LISTEN_PORT" <<'PY'
import re, sys
from pathlib import Path
path, api, listen = Path(sys.argv[1]), sys.argv[2], sys.argv[3]
text = path.read_text(encoding="utf-8") if path.is_file() else ""
def upsert(src: str, key: str, val: str) -> str:
    pat = re.compile(rf"(?m)^{re.escape(key)}=.*$")
    line = f"{key}={val}"
    if pat.search(src):
        return pat.sub(line, src)
    if src and not src.endswith("\n"):
        src += "\n"
    return src + line + "\n"
text = upsert(text, "ANET_SWITCHER_API_PORT", api)
text = upsert(text, "ANET_DOUBLE_VPN_PORT", listen)
path.write_text(text, encoding="utf-8")
print(f"synced .env API={api} WG={listen}")
PY

# ports: !override — иначе compose склеит лишний 51820 из базового yml.
if [[ -f docker-compose.override.yml ]] && grep -qE '^[[:space:]]+ports:' docker-compose.override.yml; then
  if ! grep -q 'ports: !override' docker-compose.override.yml; then
    log "fix: ports → ports: !override в docker-compose.override.yml"
    python3 - <<'PY'
from pathlib import Path
p = Path("docker-compose.override.yml")
text = p.read_text(encoding="utf-8")
new = text.replace("ports:", "ports: !override", 1)
if new == text:
    raise SystemExit("не удалось вставить ports: !override")
p.write_text(new, encoding="utf-8")
print("patched override ports: !override")
PY
  fi
  # Убедиться, что alt UDP порты опубликованы (REDIRECT без publish — silent no-op).
  if [[ -n "$ALT_PORTS" ]]; then
    IFS=',' read -r -a ALT_ARR <<< "$ALT_PORTS"
    for alt in "${ALT_ARR[@]}"; do
      [[ -z "$alt" || "$alt" == "$LISTEN_PORT" ]] && continue
      if ! grep -qE "\"${alt}:${alt}/udp\"|'${alt}:${alt}/udp'|${alt}:${alt}/udp" docker-compose.override.yml; then
        log "WARN: alt UDP ${alt} есть в double_vpn_alt_ports, но не опубликован в override — REDIRECT не поможет снаружи"
        log "      добавьте: - \"${alt}:${alt}/udp\" под ports: !override"
      fi
    done
  fi
fi

log "build"
docker compose build

log "recreate"
docker compose up -d

sleep 4
log "localhost health"
curl -fsS --connect-timeout 5 "http://127.0.0.1:${API_PORT}/health"
echo

# Кандидаты LAN IP: private из hostname -I, затем private host из double_vpn_endpoint.
LAN_CANDIDATES="$(python3 - "$CLIENT_DIR/switcher.toml" <<'PY'
import ipaddress
import subprocess
import sys
from pathlib import Path

cands: list[str] = []

def add(host: str) -> None:
    host = (host or "").strip()
    if not host or host in cands:
        return
    try:
        ip = ipaddress.ip_address(host)
    except ValueError:
        return
    if ip.version == 4 and ip.is_private and not ip.is_loopback:
        cands.append(host)

try:
    out = subprocess.check_output(["hostname", "-I"], text=True, timeout=5)
except Exception:
    out = ""
for tok in out.split():
    add(tok)

p = Path(sys.argv[1])
if p.is_file():
    try:
        import tomllib
    except ImportError:
        import tomli as tomllib
    ep = str(tomllib.loads(p.read_text(encoding="utf-8")).get("double_vpn_endpoint") or "")
    host = ep.rsplit(":", 1)[0].strip()
    if host.startswith("["):
        host = host[1:].split("]", 1)[0]
    add(host)

print(" ".join(cands))
PY
)"

# ANet /1 появляется не сразу: ждём tunnel, затем LAN health.
for _ in $(seq 1 24); do
  if docker exec anet-switcher ip -4 route 2>/dev/null | grep -q '0.0.0.0/1'; then
    break
  fi
  sleep 5
done

LAN_OK=0
if [[ -n "${LAN_CANDIDATES// /}" ]]; then
  for HOST_IP in $LAN_CANDIDATES; do
    log "LAN health try http://${HOST_IP}:${API_PORT}/health"
    if curl -fsS --connect-timeout 5 "http://${HOST_IP}:${API_PORT}/health"; then
      echo
      LAN_OK=1
      break
    fi
    echo
  done
  if [[ "$LAN_OK" -ne 1 ]]; then
    echo
    log "WARN: LAN API недоступен с host IPs (${LAN_CANDIDATES}) — возможен hairpin/NAT; localhost /health уже ок"
    docker exec anet-switcher ip -4 route || true
    curl -fsS "http://127.0.0.1:${API_PORT}/status" || true
    echo
    # Не валим update: сервис жив на loopback; hairpin — сеть хоста, не образ.
  fi
else
  log "LAN health: нет private IP кандидатов — пропускаем (localhost уже проверен)"
fi

curl -fsS "http://127.0.0.1:${API_PORT}/status" | python3 -c 'import sys,json; d=json.load(sys.stdin); print({k:d.get(k) for k in ["current_server","anet_ok","egress_ok","egress_ip","double_vpn_enabled","last_error"]}); print("docker_lan", d.get("docker_lan_routing"))'

log "host ifaces (не должно быть wg0/anet-client)"
ip -br link
log "done. backup=$BK describe=$(git describe --tags --always)"
