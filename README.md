# ANet Switcher

Сервис на **Python + FastAPI**, который при обрыве VPN переключает клиент **anet-client** на следующий сервер по схеме **round-robin**: в первую очередь по **egress IP ≠ IP текущего сервера**; handshake ANet — диагностика (и запасной критерий, если egress недоступен). При смене — обновление активного endpoint в `client.toml` (**`[[servers]].dsn`**, плюс legacy `[main] address` если есть) и **`systemctl restart anet-client`**.

Совместимость с **ANet ≥0.7**: формат клиента с **`[[servers]]` + `dsn`**, UDP handshake с frag-заголовком; API свитчера по-прежнему отдаёт **`host:port`**. Старые `client.toml` с одним `address` поддерживаются (свитчер сам допишет `[[servers]]` из списка `servers`). События (**GET /events**, webhooks), **`failover_policy`**, Docker (fat-container + remote `server_runtime`), веб-кабинет **`/ui/`** и опциональный **Double VPN** (WireGuard на хосте → NAT на ANet) — в **docs/manual.md**.

Проект сделан для **автоматизации и развёртывания** в экосистеме **[ANet](https://github.com/ZeroTworu/anet)** (Rust VPN client/server): свитчер на машине с **anet-client**, несколько **anet-server**, опционально bootstrap нод, проверка и установка релизов с GitHub, HTTP API — чтобы при сбоях и обновлениях реже править конфиги вручную.

| Документ | Содержание |
|----------|------------|
| **[docs/manual.md](docs/manual.md)** | Конфигурация, переменные окружения, SSH, systemd, полный список **API**, поведение, безопасность |
| **[docs/bootstrap.md](docs/bootstrap.md)** | Первичная установка **anet-server**, два пайплайна (с нуля / существующие ноды), плейсхолдеры, флаги **`anet_server_*`** |
| **[ROADMAP.md](ROADMAP.md)** | Планы развития |
| **[CONTRIBUTING.md](CONTRIBUTING.md)** | Dev-setup, checks, layout пакета |
| **[CHANGELOG.md](CHANGELOG.md)** | История релизов |
| **`switcher.example.toml`** | Пример всех ключей TOML |
| **`pyproject.toml`** / **`uv.lock`** | Зависимости, Ruff, pytest, mypy; установка: **`uv sync --group dev`** |
| **`requirements.txt`** | Пинны для `pip` / `install-ubuntu.sh` (экспорт из uv) |

## Требования

- **Ubuntu Server** (или близкий Debian + **systemd**), Python **3.10+**
- Установленный и настроенный **anet-client** (**`anet-client.service`**)
- Общий **`client.toml`** с ключами; все адреса из **`servers`** должны принимать те же ключи

## Быстрый запуск

### Вариант A: скрипт (рекомендуется)

```bash
git clone https://github.com/urukanich/anet-switcher.git /opt/anet-switcher
cd /opt/anet-switcher
sudo ./scripts/install-ubuntu.sh --install-apt-deps
```

Скрипт создаёт **`venv`**, ставит зависимости, при необходимости кладёт черновик **`switcher.toml`** в **`/opt/anet-client/`**, пишет **systemd**-unit и делает **`enable --now`**. Параметры: **`./scripts/install-ubuntu.sh --help`**.

Уже стоит старая версия в **`/opt/anet-switcher`** — см. **[docs/manual.md](docs/manual.md)** → **«Обновление уже развёрнутой копии»** (`git pull` + **`pip install -r requirements.txt`** в существующем **`venv`**, без затирания **`switcher.toml`**).

### Вариант B: вручную

```bash
cd /opt/anet-switcher   # каталог с репозиторием
python3 -m venv venv
./venv/bin/pip install -r requirements.txt
# либо: uv sync   (нужен https://docs.astral.sh/uv/)
sudo cp switcher.example.toml /opt/anet-client/switcher.toml
# отредактируйте /opt/anet-client/switcher.toml — см. ниже
sudo ANET_SWITCHER_CONFIG=/opt/anet-client/switcher.toml ./venv/bin/python -m uvicorn main:app --host 127.0.0.1 --port 8765 --workers 1
```

### Разработка (uv + ruff + pytest)

```bash
uv sync --group dev
pre-commit install   # опционально: ruff на commit
uv run ruff check .
uv run ruff format .
uv run mypy
uv run pytest
```

Пакет: **`anet_switcher/`**; совместимый entrypoint — корневой **`main.py`** (`uvicorn main:app`). CI: **`.github/workflows/ci.yml`** (ruff + mypy + pytest на Python 3.10/3.12).

Для постоянной работы оформите **systemd** (пример в **`anet-switcher.service`**, пути поправьте под себя) — пошагово в **[docs/manual.md](docs/manual.md)**.

## Минимальная конфигурация

В **`switcher.toml`** (путь задаётся **`ANET_SWITCHER_CONFIG`** или лежит рядом с **`main.py`**) как минимум:

- **`client_toml_path`** — ваш **`client.toml`**
- **`anet_service_name`** — юнит клиента (часто **`anet-client`**)
- **`servers`** — список **`host:port`** в порядке round-robin (лучше **≥ 2** сервера)
- **`check_interval_sec`** — интервал проверок (в коде не меньше **15**)
- **`egress_check_url`** — URL, отдающий только внешний IP (например **`https://api.ipify.org`**)

Остальные ключи и переменные окружения — в **`switcher.example.toml`** и **[docs/manual.md](docs/manual.md)**.

## Double VPN (опционально)

На хосте свитчера можно поднять **WireGuard** (`wg0`): клиенты входят по WG, интернет уходит через **anet-client**. По умолчанию выключено (`double_vpn_enabled = false`). Нужны **`wireguard-tools`**, `NET_ADMIN` / iptables.

- Peers: API **`/double-vpn/*`** и раздел UI (если фича включена)
- Клиентские `.conf` / QR: Endpoint **LAN** (`double_vpn_endpoint`) или **публичный** (`double_vpn_endpoint_public`) — один сервер, клиенты LAN и с улицы одновременно
- Мобильный LTE: ответы WG уходят через LAN (**fwmark**), не в ANet TUN; в `.conf` — DNS, MTU, IPv4 `AllowedIPs`
- Миграция с существующего **`wg-quick@wg0`**: **`POST /double-vpn/import`** (без смены уже разданных клиентских `.conf`)

Подробности, cutover и безопасность — **[docs/manual.md](docs/manual.md)** → Double VPN; ключи — **`switcher.example.toml`**.

## Базовый bootstrap ноды (кратко)

Чтобы поставить **anet-server** на «пустую» машину по SSH (zip с GitHub, **`server.toml`**, unit), нужны во **`switcher.toml`**:

- **`remote_management_enabled = true`**
- **`anet_server_bootstrap_enabled = true`**
- SSH-ключ на свитчере и доступ **`ssh-copy-id`** на ноду (см. **[docs/manual.md](docs/manual.md)** → настройка SSH)

Затем вызывается **POST /servers/bootstrap** с телом **`host`**, **`version`**, **`anet_listen`** и т.д. Полный разбор тел **bootstrap** / **bootstrap/stack**, allowlist, шаблоны и работа с SQLite — **[docs/bootstrap.md](docs/bootstrap.md)** и **GET /docs** на запущенном сервисе.

**Важно:** один процесс **uvicorn** (**`--workers 1`**). Не открывайте API в интернет без **firewall** / **reverse proxy** и при необходимости **`api_auth_enabled`** — см. **[docs/manual.md](docs/manual.md)** → безопасность.
