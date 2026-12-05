#!/usr/bin/env bash
# Установка ANet Switcher на Ubuntu/Debian: копия кода, venv + pip, опционально systemd.
# Запуск из клона репозитория (скрипт лежит в scripts/).
#
#   sudo ./scripts/install-ubuntu.sh
#   sudo ./scripts/install-ubuntu.sh --install-apt-deps
#   sudo ./scripts/install-ubuntu.sh --prefix /opt/anet-switcher --config /etc/anet/switcher.toml
#   ./scripts/install-ubuntu.sh --no-systemd --prefix "$HOME/anet-switcher"   # без root: только файлы + venv
#
# Переменные окружения (опционально): те же смыслы, что у флагов.
set -euo pipefail

INSTALL_PREFIX="${INSTALL_PREFIX:-/opt/anet-switcher}"
CONFIG_PATH="${CONFIG_PATH:-/opt/anet-client/switcher.toml}"
API_BIND="${ANET_SWITCHER_API_BIND:-127.0.0.1}"
API_PORT="${ANET_SWITCHER_API_PORT:-8765}"
DO_SYSTEMD=1
DO_START=1
INSTALL_APT=0

usage() {
  cat <<'EOF'
Установка ANet Switcher на Ubuntu/Debian (код, venv, опционально systemd).

Запуск из корня клона репозитория:
  sudo ./scripts/install-ubuntu.sh
  sudo ./scripts/install-ubuntu.sh --install-apt-deps

Флаги:
  --prefix DIR     Каталог установки (по умолчанию /opt/anet-switcher)
  --config PATH    Путь к switcher.toml для unit Environment= (по умолчанию /opt/anet-client/switcher.toml)
  --bind ADDR      Адрес uvicorn --host (по умолчанию 127.0.0.1; для всех интерфейсов: 0.0.0.0)
  --port N         Порт API (по умолчанию 8765)
  --no-systemd     Не ставить unit в /etc/systemd/system
  --no-start         Не выполнять systemctl enable --now (только при systemd)
  --install-apt-deps apt-get install -y python3 python3-venv (нужен root)
  -h, --help         Эта справка

Требования: python3; модуль venv (пакет python3-venv на минимальных образах Ubuntu).
EOF
}

log() { echo "[install-ubuntu] $*"; }

REPO_ROOT=$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)
if [[ ! -f "$REPO_ROOT/main.py" ]] || [[ ! -d "$REPO_ROOT/anet_switcher" ]] || [[ ! -f "$REPO_ROOT/requirements.txt" ]]; then
  echo "Ожидается клон репозитория: не найдены main.py / anet_switcher/ / requirements.txt рядом с scripts/ (REPO_ROOT=$REPO_ROOT)" >&2
  exit 1
fi

while [[ $# -gt 0 ]]; do
  case "${1:-}" in
    --prefix)
      INSTALL_PREFIX="${2:?}"
      shift 2
      ;;
    --config)
      CONFIG_PATH="${2:?}"
      shift 2
      ;;
    --bind)
      API_BIND="${2:?}"
      shift 2
      ;;
    --port)
      API_PORT="${2:?}"
      shift 2
      ;;
    --no-systemd)
      DO_SYSTEMD=0
      shift
      ;;
    --no-start)
      DO_START=0
      shift
      ;;
    --install-apt-deps)
      INSTALL_APT=1
      shift
      ;;
    -h|--help)
      usage
      exit 0
      ;;
    *)
      echo "Неизвестный аргумент: $1" >&2
      usage >&2
      exit 1
      ;;
  esac
done

if [[ "$DO_SYSTEMD" == 1 ]] && [[ "${EUID:-0}" -ne 0 ]]; then
  echo "Для установки systemd unit нужен root (sudo). Либо используйте --no-systemd." >&2
  exit 1
fi

if [[ "$INSTALL_APT" == 1 ]]; then
  if [[ "${EUID:-0}" -ne 0 ]]; then
    echo "--install-apt-deps требует root." >&2
    exit 1
  fi
  log "Установка пакетов: python3, python3-venv"
  export DEBIAN_FRONTEND=noninteractive
  apt-get update -qq
  apt-get install -y --no-install-recommends python3 python3-venv
  # Double VPN (опционально): sudo apt-get install -y wireguard-tools
fi

if ! command -v python3 >/dev/null 2>&1; then
  echo "Не найден python3. Установите python3 и python3-venv или запустите с --install-apt-deps под sudo." >&2
  exit 1
fi

if ! python3 -c 'import venv' 2>/dev/null; then
  echo "Нет модуля venv (часто пакет python3-venv). Запустите: sudo apt-get install -y python3 python3-venv" >&2
  exit 1
fi

log "Копирование в $INSTALL_PREFIX из $REPO_ROOT"
mkdir -p "$INSTALL_PREFIX"

if command -v rsync >/dev/null 2>&1; then
  rsync -a \
    --exclude '.git/' \
    --exclude 'venv/' \
    --exclude '__pycache__/' \
    --exclude '.pytest_cache/' \
    --exclude '.cursor/' \
    --exclude '*.pyc' \
    "$REPO_ROOT/" "$INSTALL_PREFIX/"
else
  log "rsync не найден — копирую через tar (или: apt install rsync)"
  tar -C "$REPO_ROOT" \
    --exclude='./.git' \
    --exclude='./venv' \
    --exclude='./__pycache__' \
    --exclude='./.pytest_cache' \
    --exclude='./.cursor' \
    -cf - . | tar -C "$INSTALL_PREFIX" -xf -
fi

log "Создание venv и pip install -r requirements.txt"
python3 -m venv "$INSTALL_PREFIX/venv"
# shellcheck source=/dev/null
source "$INSTALL_PREFIX/venv/bin/activate"
python -m pip install -q --upgrade pip
python -m pip install -q -r "$INSTALL_PREFIX/requirements.txt"
deactivate

CONFIG_DIR=$(dirname "$CONFIG_PATH")
if [[ "${EUID:-0}" -eq 0 ]]; then
  mkdir -p "$CONFIG_DIR"
  if [[ ! -f "$CONFIG_PATH" ]]; then
    if [[ -f "$INSTALL_PREFIX/switcher.example.toml" ]]; then
      cp -a "$INSTALL_PREFIX/switcher.example.toml" "$CONFIG_PATH"
      log "Создан черновик конфига: $CONFIG_PATH — отредактируйте перед продакшеном"
    fi
  else
    log "Конфиг уже есть, не трогаю: $CONFIG_PATH"
  fi
else
  log "Не root: пропускаю создание $CONFIG_PATH (создайте каталог и файл вручную или запустите с sudo)"
fi

UNIT_PATH=/etc/systemd/system/anet-switcher.service
if [[ "$DO_SYSTEMD" == 1 ]]; then
  log "Запись $UNIT_PATH"
  cat >"$UNIT_PATH" <<EOF
# Сгенерировано scripts/install-ubuntu.sh — не редактируйте вручную без необходимости;
# для смены путей перезапустите скрипт или поправьте unit и выполните daemon-reload.

[Unit]
Description=ANet Switcher (round-robin failover)
After=network-online.target anet-client.service
Wants=network-online.target

[Service]
Type=simple
User=root
Group=root
WorkingDirectory=$INSTALL_PREFIX
Environment=ANET_SWITCHER_CONFIG=$CONFIG_PATH
ExecStart=$INSTALL_PREFIX/venv/bin/python -m uvicorn main:app --host $API_BIND --port $API_PORT --workers 1

Restart=on-failure
RestartSec=10
StandardOutput=journal
StandardError=journal
SyslogIdentifier=anet-switcher

[Install]
WantedBy=multi-user.target
EOF
  systemctl daemon-reload
  if [[ "$DO_START" == 1 ]]; then
    systemctl enable --now anet-switcher.service
    log "Сервис: systemctl status anet-switcher"
  else
    log "Пропуск start: при необходимости: sudo systemctl enable --now anet-switcher"
  fi
else
  log "Проверка вручную:"
  echo "  cd $INSTALL_PREFIX && ANET_SWITCHER_CONFIG=$CONFIG_PATH ./venv/bin/python -m uvicorn main:app --host $API_BIND --port $API_PORT --workers 1"
fi

log "Готово."
