# ANet Switcher

Сервис на **Python + FastAPI** для экосистемы **[ANet](https://github.com/ZeroTworu/anet)**: на машине с **anet-client** следит за VPN и при обрыве переключает endpoint по **round-robin** (в первую очередь по **egress IP**; handshake ANet — диагностика и запасной критерий). При смене обновляет активный сервер в `client.toml` (`[[servers]].dsn`, плюс legacy `[main] address`) и перезапускает клиент (`systemd` или **process** в Docker).

Совместимость с **ANet ≥0.7**. Актуальная версия — последний тег на **[GitHub Releases](https://github.com/urukanich/anet-switcher/releases)**. Для продакшена берите **релизный тег**, а не ветку **`master`/`main`**: там может быть незавершённая разработка.

### Что умеет сейчас

- Failover: **`failover_policy`**, grace/streak, **align_egress**
- Наблюдаемость: **`/status`**, **`/servers/status`**, **`/client/stats`**, **`/metrics/speed`**, **`/events`** (+ webhooks)
- Веб-кабинет **`/ui/`**, OpenAPI **`/docs`**
- Docker fat-container (свитчер + anet-client); remote **`server_runtime=docker`**, migrate нод
- Bootstrap / configure серверов по SSH, проверка и apply релизов ANet с GitHub
- Опциональный **Double VPN**: WireGuard **в контейнере** → NAT на ANet (peers, `.conf`/QR, LAN+public Endpoint, LTE/fwmark)
- Backup API, rate limit / confirm на опасные POST, audit с **actor**

| Документ | Содержание |
|----------|------------|
| **[docs/manual.md](docs/manual.md)** | Конфиг, env, Docker, systemd, полный **API**, безопасность |
| **[docs/bootstrap.md](docs/bootstrap.md)** | Установка **anet-server**, пайплайны bootstrap |
| **[ROADMAP.md](ROADMAP.md)** | Планы |
| **[CHANGELOG.md](CHANGELOG.md)** | История релизов |
| **[CONTRIBUTING.md](CONTRIBUTING.md)** | Dev-setup |
| **`switcher.example.toml`** | Пример ключей TOML |
| **`docker-compose.yml`** / **`Dockerfile`** | Рекомендуемый запуск |
| **`pyproject.toml`** / **`uv.lock`** | Зависимости; **`uv sync --group dev`** |

## Требования

- **Ubuntu Server** (или близкий Debian), Docker **или** Python **3.10+** + **systemd**
- Настроенный **anet-client** и общий **`client.toml`**; адреса из **`servers`** принимают те же ключи
- Для Docker: **`NET_ADMIN`**, **`/dev/net/tun`**, **bridge** + publish портов (без **`network_mode: host`** — маршруты хоста не трогаем)

## Установка

**Предпочтительно:** артефакт/дерево с **[Releases](https://github.com/urukanich/anet-switcher/releases)** (конкретный тег). Не клонируйте «голый» `master` для боевого хоста.

```bash
# подставьте тег с страницы Releases, например v1.2.3
VER=vX.Y.Z
curl -fsSL -o /tmp/anet-switcher.tgz \
  "https://github.com/urukanich/anet-switcher/archive/refs/tags/${VER}.tar.gz"
sudo mkdir -p /opt/anet-switcher
sudo tar -xzf /tmp/anet-switcher.tgz -C /opt/anet-switcher --strip-components=1
```

Либо: `git clone --branch <tag> --depth 1 https://github.com/urukanich/anet-switcher.git /opt/anet-switcher`.

### Вариант A: Docker (рекомендуется)

Свитчер и **anet-client** в одном fat-container (`client_runtime=process`). **Готовый образ в registry не публикуется** — собираете локально из дерева релиза (`Dockerfile` / `docker compose build`).

```bash
cd /opt/anet-switcher
mkdir -p data/state
# switcher.toml + client.toml (+ ключи) → ./data/
# ориентир: switcher.example.toml → data/switcher.toml
sudo docker compose up -d --build
```

Кабинет: **`http://<host>:8765/ui/`** (порт из compose). Double VPN: **`ANET_DOUBLE_VPN=1`**, Endpoint в `.conf` = **IP/DNS хоста** + published UDP; `wireguard-tools` уже в образе. На bridge после ANet `/1` LAN API держит **`docker_lan_routes`**; на образе без этого фикса добавьте LAN-префикс хоста в **`exclude_route_for`** локального **`client.toml`**. Подробности — **[docs/manual.md](docs/manual.md)** → Docker.

Уже крутите свитчер на **systemd** и хотите уйти в контейнер: **`scripts/migrate-host-to-docker.sh`** (на хосте от root).

Обновление: **`sudo ./scripts/update-docker-switcher.sh vX.Y.Z`** (релизный тег, override/конфиги не затираются). Вручную: возьмите **новый релизный тег**, сохраните **`docker-compose.override.yml`**, снова **`docker compose up -d --build`**. Не опирайтесь на `git pull` с `master`. После подъёма ANet проверьте **`http://<LAN-IP>:8765/health`**, не только localhost.

### Вариант B: systemd (`install-ubuntu.sh`)

Если Docker не нужен:

```bash
cd /opt/anet-switcher   # дерево с релизного тега, см. выше
sudo ./scripts/install-ubuntu.sh --install-apt-deps
```

Скрипт создаёт **`venv`**, зависимости, черновик **`switcher.toml`**, unit и **`enable --now`**. Справка: **`./scripts/install-ubuntu.sh --help`**. Обновление развёрнутой копии — **[docs/manual.md](docs/manual.md)** → «Обновление уже развёрнутой копии» (снова с **релиза**, не с `master`).

### Разработка

```bash
uv sync --group dev
pre-commit install   # опционально
uv run ruff check . && uv run ruff format . && uv run mypy && uv run pytest
```

Пакет: **`anet_switcher/`**; entrypoint — **`main:app`**. CI: **`.github/workflows/ci.yml`**.

## Минимальная конфигурация

В **`switcher.toml`** (`ANET_SWITCHER_CONFIG` или путь по умолчанию) как минимум:

- **`client_toml_path`**, **`anet_service_name`** (для systemd) / **`client_runtime`**
- **`servers`** — список **`host:port`** (лучше **≥ 2**)
- **`check_interval_sec`** (в коде не меньше **15**)
- **`egress_check_url`** — URL, отдающий только внешний IP

Остальное — **`switcher.example.toml`** и **[docs/manual.md](docs/manual.md)**.

## Double VPN (опционально)

WireGuard (`wg0`) **внутри fat-container** (не на netns хоста): клиенты → published UDP → WG → интернет через **anet-client**. По умолчанию выкл. (`double_vpn_enabled` / **`ANET_DOUBLE_VPN`**).

- API **`/double-vpn/*`** и раздел UI
- `.conf` / QR: Endpoint **LAN** или **public** = адрес **хоста** + порт из compose; PSK; import из **`wg-quick`**
- Мобильный LTE: ответы WG через контейнерный eth0 (**fwmark**); опц. **`double_vpn_alt_ports`** (UDP 443→listen, publish в compose)

Подробности — **[docs/manual.md](docs/manual.md)** → Double VPN.

## Bootstrap ноды (кратко)

**`remote_management_enabled`**, **`anet_server_bootstrap_enabled`**, SSH-ключ → **POST /servers/bootstrap** (и stack). Полный разбор — **[docs/bootstrap.md](docs/bootstrap.md)**.

**Важно:** один процесс **uvicorn** (`--workers 1`). Не открывайте API в интернет без firewall / reverse proxy и при необходимости **`api_auth_enabled`** — **[docs/manual.md](docs/manual.md)** / **[SECURITY.md](SECURITY.md)**.
