# Руководство оператора — ANet Switcher

Полная документация по конфигурации, API, SSH, systemd и безопасности. Краткий обзор сервиса и минимальный запуск — в корневом **[README.md](../README.md)**. Сценарии **bootstrap** и два пайплайна конфигурации — **[bootstrap.md](bootstrap.md)**. Планы развития — **[ROADMAP.md](../ROADMAP.md)**. Пример всех ключей TOML — **`../switcher.example.toml`**.

---

## Целевая платформа

Расчёт на **Ubuntu Server** (и близкие Debian-based системы): **anet-switcher** и **anet-client** крутятся как **systemd**-юниты, в продакшене обычно от **root** — нужен доступ к **`systemctl`**, к **`/proc/net/dev`** (статистика по интерфейсу туннеля), к каталогам **`/opt/anet-client`** и т.п. Под другие ОС проект не настраивается и не тестируется.

## Основания для переподключения

Поведение зависит от **`failover_policy`** (дефолт **`egress_first`**):

| Политика | Когда нужно действие | Что делается |
|----------|----------------------|--------------|
| **`egress_first`** (default) | egress ≠ IP сервера; или egress недоступен **и** handshake плохой | если egress IP ∈ `servers` — sync на него (без restart при живом ANet); иначе следующий round-robin + restart (один сервер — только restart) |
| **`switcher_full`** | `not anet_ok` **или** egress не совпадает | то же изменение `client.toml` + restart |
| **`client_native`** | те же критерии, что у **`egress_first`** | **только** restart **без** смены endpoint (failover оставляет **anet-client** по своему **`[[servers]]`**); **POST /switch** → **400** |

При **`egress_first`** / **`client_native`** один лишь неуспешный handshake при **совпавшем** egress сервер **не** меняет. Поле **`anet`** в **GET /servers/status** — диагностика.

Перед сменой endpoint при **живом mismatch** (ANet+egress ок, IP ≠ server) и при **совместном fail** (handshake и egress оба плохие) действуют **streak** (2 подряд проверки) и **grace** (~120 с после switch/restart) — чтобы краткий DNS/timeout-блип не крутил round-robin. После подтверждённого joint-fail — **один повтор** egress-check; если egress ожил и совпал с server — switch отменяется. Одиночный `!anet_ok` при живом matching egress в **`switcher_full`** по-прежнему сразу.

### ANet ≥0.7 и обратная совместимость

| Слой | Поведение |
|------|-----------|
| **`client.toml`** | Актуальный формат: **`[[servers]]` + `dsn`** (`quic://host:port`, …). Legacy **`[main] address`** читается и при наличии обновляется вместе с `dsn`. |
| **Автодописывание** | Если `[[servers]]` нет — блоки создаются из **`servers`** в `switcher.toml` (цикл проверки, **POST /switch**, **POST /servers/config/apply-client**). Схема по умолчанию **`client_toml_dsn_scheme`** (`quic`), либо из записи вида `quic://…` / `ssh://…` в `servers`. |
| **API** | По-прежнему **`host:port`** (`current_server`, `servers[].server`, тела bootstrap `client_address`). В `switcher.toml` можно писать и `host:port`, и `quic://host:port` — в ответах API endpoint нормализуется к `host:port`. |
| **Handshake-зонд** | UDP Phase I→II с **2-байтовым frag-заголовком** (как у anet ≥0.7). |
| **Шаблоны SQLite** | Старый шаблон только с `address` **не отвергается**; при apply свитчер допишет `[[servers]]`, в ответе будет **`client_toml_format.warnings`**. |

## Требования

- **Ubuntu Server** (или совместимый дистрибутив с systemd и типичным деревом `/opt`).
- Python 3.10+
- Запущенный и настроенный **anet-client** (systemd unit `anet-client.service`)
- Один общий **client.toml** с ключами; все серверы в списке должны быть доступны с теми же ключами (один `server_pub_key` на пул серверов или одинаковые ключи на всех)
- **Double VPN** (опционально): пакет **`wireguard-tools`** (`sudo apt-get install -y wireguard-tools`), `iptables`, права на создание iface / NAT

## Установка

На Ubuntu/Debian из‑за PEP 668 пакеты не ставятся в системный Python через `pip install` в обход venv — используйте **виртуальное окружение**. В продакшене удобно держать проект в **`/opt/anet-switcher`** и запускать через **`anet-switcher.service`** (см. раздел про systemd).

### Скрипт установки (Ubuntu)

Из клона репозитория на целевой машине:

```bash
git clone https://github.com/urukanich/anet-switcher.git /opt/anet-switcher
cd /opt/anet-switcher
sudo ./scripts/install-ubuntu.sh --install-apt-deps
```

Скрипт **`scripts/install-ubuntu.sh`**: копирует дерево проекта в **`--prefix`** (по умолчанию **`/opt/anet-switcher`**), создаёт **`venv`**, **`pip install -r requirements.txt`**, при отсутствии файла копирует **`switcher.example.toml`** в **`--config`** (по умолчанию **`/opt/anet-client/switcher.toml`**), пишет **`/etc/systemd/system/anet-switcher.service`** и выполняет **`systemctl enable --now`** (отключить автозапуск: **`--no-start`**; без unit: **`--no-systemd`**). API по умолчанию слушает **`127.0.0.1:8765`** (смена: **`--bind 0.0.0.0`** / **`--port`**). Справка: **`./scripts/install-ubuntu.sh --help`**.

Файл **`anet-switcher.service`** в корне репозитория — ориентир для ручной правки; скрипт генерирует unit заново с вашими путями.

### Вручную (venv)

```bash
cd /opt/anet-switcher   # или другой каталог на сервере
python3 -m venv venv
source venv/bin/activate
pip install -r requirements.txt
```

Установка зависимостей идёт в каталог `venv/` внутри проекта (права на запись в этот каталог — у того пользователя, от кого вы запускаете `pip`; unit в репозитории рассчитан на **root**).

### Обновление уже развёрнутой копии

Код уже лежит, например, в **`/opt/anet-switcher`**, **`switcher.toml`** не внутри репозитория — его **не перезаписывайте** при обновлении.

**Вариант 1 — только код и зависимости (без перегенерации unit):**

```bash
sudo systemctl stop anet-switcher
cd /opt/anet-switcher   # ваш каталог
git fetch && git checkout <ветка> && git pull
./venv/bin/pip install -r requirements.txt
sudo systemctl start anet-switcher
```

**Вариант 2 — снова `install-ubuntu.sh`** с тем же **`--prefix`** и **`--config`**, что у вас в **`Environment=ANET_SWITCHER_CONFIG`** в unit. Скрипт пересинхронизирует дерево и **`venv`**, заново запишет **`/etc/systemd/system/anet-switcher.service`** — задайте те же **`--bind`** / **`--port`**, что были (иначе unit сбросится на **`127.0.0.1:8765`**). Удобно, если хотите выровнять unit с репозиторием.

После обновления сверьте **`switcher.example.toml`** с вашим **`switcher.toml`**: в новых версиях могут появиться ключи (опциональные с дефолтами). **`rsync --delete`** в скрипте удаляет из префикса файлы, которых нет в репозитории (кроме исключений) — не храните в каталоге установки единственные копии чего-либо важного.

## Конфигурация

Создайте конфиг (например, рядом с клиентом):

```bash
sudo cp /opt/anet-switcher/switcher.example.toml /opt/anet-client/switcher.toml
sudo nano /opt/anet-client/switcher.toml
```

Минимально задайте:

- **client_toml_path** — путь к `client.toml` (активный сервер: первый `[[servers]].dsn` и/или legacy `[main] address`).
- **anet_service_name** — имя systemd-сервиса, по умолчанию `anet-client`.
- **servers** — список `host:port` (или `quic://host:port` / другой DSN) в порядке round-robin; в API всегда `host:port`.
- **client_toml_dsn_scheme** — схема для авто-`[[servers]].dsn`, если в записи `servers` нет `://` (по умолчанию **`quic`**).
- **check_interval_sec** — интервал проверки (секунды), не меньше 15.
- **egress_check_url** — URL, возвращающий только внешний IP (default `https://api.ipify.org`). Hostname резолвится отдельно; успешный IP кэшируется ~1 ч — при DNS-блипе (`Temporary failure in name resolution`) запрос идёт на кэш с `Host`/SNI. Запасной вариант оператора: URL с **IP в host** (без DNS), если сервис отвечает по IP (для HTTPS сертификат должен покрывать IP, либо HTTP). Joint-fail с таймаутом ANet дополнительно смягчается streak/grace/retry (см. выше).
- **egress_via_iface** — iface TUN для egress-check (default **`anet-client`**; пусто/`off` — не требовать). Не путать с **`probe_via_iface`**.
- **probe_via_iface** — underlay iface для проб пула (**GET /servers/status**, **/servers/observability**: ANet handshake, SSH, ICMP, TCP RTT, bandwidth SSH). **По умолчанию включено:** пусто → **`double_vpn_lan_iface`** или **`eth0`**. Явно **`off`** — default route (standby могут идти через ANet TUN). Env: **`ANET_PROBE_VIA_IFACE`**. Egress IP по-прежнему через TUN (`egress_via_iface`). В **Docker bridge** underlay контейнера — обычно **`eth0`** (не путать с NIC хоста `ens3`/`enp…`). На **systemd без Docker** при нестандартном имени NIC задайте iface вручную (`ip -br link`).
- **docker_lan_routes** / **docker_lan_cidrs** — только Docker bridge: после full-tunnel ANet (`/1`) LAN хоста не on-link, ответы published API/UI иначе уходят в TUN. По умолчанию: узкий **/24** из private **`double_vpn_endpoint`**; если endpoint не private IP — RFC1918 (`10/8`, `172.16/12`, `192.168/16`); явный список — **`docker_lan_cidrs`**. Маршруты через gateway underlay (`eth0`). Heal на старте (отложенно после появления `/1`), в check-loop и после restart anet-client (вместе с fwmark). **GET /status** → **`docker_lan_routing`**. Выкл.: `docker_lan_routes = false` / `ANET_DOCKER_LAN_ROUTES=0`. На systemd-хосте не применяется. Совместимый обход — LAN-префикс в **`exclude_route_for`** у **`client.toml`** (см. Docker); **apply-client** merge'ит такие префиксы.
- **failover_policy** — `egress_first` | `switcher_full` | `client_native` (по умолчанию **`egress_first`**).
- **event_persist_path** / **event_persist_max** — SQLite для **GET /events** (по умолчанию `anet-switcher-events.sqlite` рядом со state / `switcher.toml`; `""` — выкл., тогда in-memory **event_history_max**). Env: **`ANET_EVENT_PERSIST_PATH`**, **`ANET_EVENT_PERSIST_MAX`**.
- **event_webhook_urls** / **event_history_max** / **event_webhook_timeout_sec** — webhooks; **event_history_max** — только если персист выключен.
- **client_runtime** — `systemd` | `process` (в Docker-образе — **`process`**).
- **server_runtime** — `systemd` | `docker` для удалённых нод (bootstrap/apply/restart; per-host в SQLite **`host_runtime`**).

**Bootstrap и централизованный configure через SQLite** — отдельный документ **[bootstrap.md](bootstrap.md)** (два пайплайна, плейсхолдеры, флаги **`anet_server_*`**).

Переменные окружения (опционально):

- `ANET_SWITCHER_CONFIG` — путь к TOML-конфигу.
- `ANET_CLIENT_TOML` — путь к client.toml.
- `ANET_SERVICE_NAME` — имя сервиса anet-client.
- `ANET_SWITCHER_INTERVAL` — интервал проверки (сек).
- `ANET_EGRESS_URL` — URL для проверки egress IP.
- `ANET_PROBE_VIA_IFACE` — underlay iface для проб пула (см. **probe_via_iface**).
- `ANET_SWITCHER_API_HOST` / `ANET_SWITCHER_API_PORT` — хост/порт API (по умолчанию 127.0.0.1:8765).
- `ANET_API_AUTH` — `1`/`true` — включить проверку HTTP-авторизации на защищённых маршрутах (см. **Безопасность**).
- `ANET_API_BEARER_TOKEN` — общий секрет: заголовок `Authorization: Bearer …` или `X-API-Key: …`.
- `ANET_API_BASIC_USER` / `ANET_API_BASIC_PASSWORD` — опционально пара для **HTTP Basic** (можно вместе с Bearer — достаточно одного успешного способа).
- `ANET_STATE_FILE` — путь к JSON со счётчиком переключений и `last_switch_at`; **пустая строка** отключает персистентность (переопределяет TOML).
- `ANET_STATE_HISTORY_MAX` — сколько последних переключений держать в истории в файле и в **GET /status** (`0` = только счётчик и время).
- `ANET_CLIENT_STATS_FILE` — путь к JSON со статистикой клиента для **GET /client/stats**.
- `ANET_CLIENT_STATS_IFACE` — имя сетевого интерфейса на сервере (Ubuntu: счётчики из `/proc/net/dev`).
- `ANET_SPEED_MIN_INTERVAL` — минимальный интервал (сек) между замерами для **GET /metrics/speed** (по умолчанию 8).
- `ANET_SPEED_SERVER_RTT` — `1`/`true`: к ответу **GET /metrics/speed** добавить TCP connect до каждого `servers`.
- `ANET_FAILOVER_POLICY` — `egress_first` | `switcher_full` | `client_native` (то же, что **`failover_policy`** в TOML).
- `ANET_EVENT_WEBHOOK_TIMEOUT` — таймаут HTTP POST webhook (сек, по умолчанию 5).
- `ANET_EVENT_HISTORY_MAX` — размер кольца событий в памяти (по умолчанию 100; `0` — без истории).
- `ANET_SPEED_TCP_TIMEOUT` — таймаут TCP connect (сек) для этого замера.
- `ANET_REMOTE_MANAGEMENT` — `1`/`true` — включить удалённое управление серверами по SSH (см. ниже).
- `ANET_SSH_USER` — пользователь SSH на серверах (по умолчанию `root`).
- `ANET_SSH_KEY_PATH` — путь к приватному ключу; пусто — agent и стандартные `~/.ssh/id_*`.
- `ANET_SERVER_SERVICE` — имя systemd-сервиса на удалённых серверах (по умолчанию `anet-server`).
- `ANET_SSH_EXEC_TIMEOUT` — таймаут выполнения удалённой команды (сек).
- `ANET_GITHUB_REPO` — репозиторий для проверки релизов (`owner/repo`).
- `ANET_CLIENT_VERSION_FILE` — путь к файлу с тегом клиента на хосте свитчера.
- `ANET_SERVER_INSTALL_DIR` — каталог установки anet-server на удалённых серверах (по умолчанию **`/root/server`**).
- `ANET_SERVER_VERSION_FILE` — файл тега на серверах; переменная **не задана** → **`$ANET_SERVER_INSTALL_DIR/anet.tag`** (или `/root/server/anet.tag`); **задана пустой** — отключить проверку серверов.
- `ANET_GITHUB_TOKEN` — токен для GitHub API (опционально).
- `ANET_GITHUB_CACHE_SEC` / `ANET_GITHUB_API_TIMEOUT` — кэш и таймаут запроса к GitHub.
- `ANET_GITHUB_DOWNLOAD_TIMEOUT` — таймаут скачивания артефактов релиза (сек), по умолчанию 300.
- `ANET_UPDATES_APPLY` — `1`/`true` — разрешить **POST /updates/apply** (иначе эндпоинт отвечает **403**).
- `ANET_SERVER_BOOTSTRAP` — `1`/`true` — разрешить **POST /servers/bootstrap** (иначе **403**).
- `ANET_BOOTSTRAP_CREDENTIALS` — `1`/`true` — разрешить **POST /servers/bootstrap/stack** (пароль SSH в теле запроса; иначе **403**). Имеет смысл только вместе с **`remote_management_enabled`**, **`anet_server_bootstrap_enabled`** и защищённым доступом к API.
- `ANET_BOOTSTRAP_SERVER_TOML_TEMPLATE` / `ANET_BOOTSTRAP_UNIT_TEMPLATE` — пути к файлам-шаблонам (см. TOML-аналоги).
- `ANET_BOOTSTRAP_SERVER_TOML_NAME` — имя `server.toml` в каталоге установки на ноде (по умолчанию `server.toml`).
- `ANET_SERVER_CONFIGURE` — `1`/`true` — разрешить API **GET/POST/DELETE /servers/config/...** и **POST /servers/configure**.
- `ANET_SERVER_CONFIG_DB` — путь к файлу SQLite (иначе по умолчанию рядом с **`state_persistence_path`**: `anet-server-config.sqlite`).
- `ANET_CLIENT_INSTALL_DIR` — каталог установки клиента на хосте свитчера (по умолчанию `/opt/anet-client`).
- `ANET_CLIENT_BINARY` / `ANET_SERVER_BINARY` — имена исполняемых файлов в zip-архивах релиза (по умолчанию `anet-client` / `anet-server`).
- `ANET_UPDATES_LINUX_ARCH` — принудительно `amd64` или `arm64` для выбора zip клиента (`client-linux-{arch}_…`), если автоопределение `uname -m` не подходит.
- `ANET_POST_RATE_LIMIT` — максимум **POST** в минуту (скользящее окно 60 с); **`0`** — без лимита. TOML: **`api_post_rate_limit_per_minute`**.
- `ANET_POST_RATE_LIMIT_DANGEROUS` — отдельный лимит на опасные POST (`/switch`, apply, bootstrap, configure, migrate, …); TOML: **`api_post_rate_limit_dangerous_per_minute`**.
- `ANET_POST_RATE_LIMIT_BY_TOKEN` — `0`/`false` — ключ лимита только IP; иначе IP+actor (Basic user / bearer). TOML: **`api_post_rate_limit_by_token`**.
- `ANET_DANGEROUS_POST_CONFIRM` — `1`/`true` — опасные POST требуют **`confirm=true`** / **`?confirm=1`** / **`X-Confirm-Action: true`** (`dry_run` без confirm). TOML: **`api_dangerous_post_confirm`**.
- `ANET_DOUBLE_VPN` — `1`/`true` — Double VPN (WireGuard на хосте свитчера). TOML: **`double_vpn_enabled`**.
- `ANET_DOUBLE_VPN_ENDPOINT` — LAN `host:port` для клиентских `.conf`/QR (`?endpoint=lan`, default). TOML: **`double_vpn_endpoint`**.
- `ANET_DOUBLE_VPN_ENDPOINT_PUBLIC` — внешний `host:port` при пробросе WG наружу (`?endpoint=public`). TOML: **`double_vpn_endpoint_public`**.
- `ANET_DOUBLE_VPN_AUTOSTART` — `1`/`true` — поднять `wg0` при старте API (нужны **wireguard-tools**, `NET_ADMIN`). TOML: **`double_vpn_autostart`**.
- `ANET_DOUBLE_VPN_LAN_IFACE` / `ANET_DOUBLE_VPN_FWMARK` / `ANET_DOUBLE_VPN_ALT_PORTS` — LAN iface, fwmark ответов WG, CSV alt UDP ports. TOML: **`double_vpn_lan_iface`**, **`double_vpn_fwmark`**, **`double_vpn_alt_ports`**.
- `ANET_DOUBLE_VPN_HOST_ON_WAN` / `ANET_DOUBLE_VPN_ANET_TABLE` — хост на WAN / table ANet (см. **`double_vpn_host_on_wan`**).
- `ANET_DOUBLE_VPN_PORT` / `ANET_DOUBLE_VPN_ADDRESS` / `ANET_DOUBLE_VPN_IFACE` / `ANET_DOUBLE_VPN_DNS` / `ANET_DOUBLE_VPN_ANET_IFACE` / `ANET_DOUBLE_VPN_DB` / `ANET_DOUBLE_VPN_DATA_DIR` — см. **`switcher.example.toml`**.

Дополнительно в TOML (управление ANet-серверами по SSH):

- **remote_management_enabled** — пока `false`, эндпоинты `POST /servers/...` (кроме случаев, где указано иначе) возвращают **403**.
- **ssh_remote_user**, **ssh_key_path**, **anet_server_service_name**, **ssh_exec_timeout_sec**.
- **ssh_exec_allowed_prefixes** — непустой список строк: для `.../exec` разрешены только команды, равные префиксу или начинающиеся с `префикс + пробел` (например `systemctl` разрешит `systemctl restart anet-server`).

**Проверка обновлений (GET /updates/check):** рядом с бинарником клиента и сервера лежит **файл с одной строкой** — тег релиза (например `v0.5.1` или `0.5.1`). Если файла нет или строка пустая, считается, что **обновление нужно**. Сравнение с последним тегом на GitHub Releases ([`releases/latest`](https://docs.github.com/en/rest/releases/releases#get-the-latest-release) для репозитория из конфига).

**Клиент** на машине со свитчером, как правило, тоже работает как **systemd**-юнит (**`anet_service_name`**, по умолчанию `anet-client`): при переустановке/обновлении бинарника и файла тега нужно остановить сервис, заменить файлы и снова запустить (`systemctl`), **не трогая** `client.toml`. Это зеркалит сценарий на удалённых серверах, где **anet-server** управляется через **`anet_server_service_name`**.

На **удалённых серверах** каталог установки по умолчанию **`/root/server`**: после развёртывания архива исполняемый **`anet-server`** и файл тега (например **`anet.tag`**) должны лежать в этой директории. **Конфиги** (`server.toml` и любые другие настройки) **не изменяются** — ни при **GET /updates/check**, ни при **POST /updates/apply** (только бинарь и файл тега).

- **anet_github_repo** — `owner/repo` (по умолчанию `ZeroTworu/anet`).
- **anet_client_version_file** — абсолютный путь к файлу тега **на хосте свитчера** (рядом с бинарником клиента; перезапуск выполняет **`anet_service_name`**). Нужен и для check, и для apply по клиенту.
- **anet_server_install_dir** — каталог установки **anet-server** на удалённых машинах (по умолчанию **`/root/server`**).
- **anet_server_version_file** — путь к файлу тега на каждом сервере; если ключ **не задан** (и нет **`ANET_SERVER_VERSION_FILE`**), используется **`{anet_server_install_dir}/anet.tag`**. Пустая строка в TOML — не проверять серверы. Чтение по SSH (нужны `remote_management_enabled` и доступ по SSH).
- **github_releases_cache_sec**, **github_api_timeout_sec**, **github_download_timeout_sec**, опционально **github_token** или переменная **`ANET_GITHUB_TOKEN`** (лимиты API GitHub).

**Применение обновлений (POST /updates/apply)** — по умолчанию **выключено** (`updates_apply_enabled = false`). После включения свитчер для выбранной версии релиза (`latest` или явный тег) скачивает с GitHub Releases zip-архивы в ожидаемом формате имени: клиент — `client-linux-{amd64|arm64}_{версия_без_v}.zip`, сервер — `server_{версия_без_v}.zip`; из архива извлекается файл с именем **`anet_client_binary_name`** / **`anet_server_binary_name`**. **Клиент:** на машине свитчера `systemctl stop` → замена бинарника в **`anet_client_install_dir`** и перезапись **`anet_client_version_file`** → `systemctl start` (**`anet_service_name`**). **Серверы:** для каждого хоста из `servers` (или подмножества в теле запроса) по SSH — stop **`anet_server_service_name`**, загрузка бинарника в **`anet_server_install_dir`**, запись файла тега (**`anet_server_version_file`**), start. Требуется **`remote_management_enabled`** и рабочий SSH так же, как для остальных **POST /servers/...**. Если `target` = `both` и обновление **клиента** завершилось с ошибкой, обновление серверов **не выполняется**. **На один процесс** uvicorn одновременно выполняется **не больше одного** apply (синхронного или фонового); повторный **POST** — **409** «обновление уже выполняется».

- **updates_apply_enabled** — явное включение **POST /updates/apply** (или env **`ANET_UPDATES_APPLY`**).
- **anet_client_install_dir**, **anet_client_binary_name**, **anet_server_binary_name** — путь и имена бинарников (см. `switcher.example.toml`).
- **updates_linux_arch_override** — `amd64` или `arm64`, если автоопределение архитектуры на сервере Ubuntu не подходит.
- **state_persistence_path** — JSON для **`switches_count`** / **`last_switch_at`** (и опционально истории); пустая строка отключает; если ключ не задан в TOML — путь по умолчанию рядом с `switcher.toml`.
- **state_switch_history_max** — число последних переключений в **`switch_history`** (**GET /status**); default **`20`** (Env: **`ANET_STATE_HISTORY_MAX`**); **`0`** — пустой массив, только счётчик и время. Пишется в state JSON при **`state_persistence_path`**. По history считается **flap** (быстрый A→B→A за ~15 мин): поля **`flap`**, **`flap_count`**, **`last_flap_at`** в **GET /status**.
- **client_stats_file** — путь к JSON (опционально): поля **`rx_bytes`** / **`tx_bytes`** или алиасы **`bytes_in`** / **`bytes_out`**; при желании **`connections`**, **`uptime_seconds`**.
- **client_stats_network_iface** — имя интерфейса на Ubuntu: накопительные **`rx_*`** / **`tx_*`** из **`/proc/net/dev`**.
- **client_stats_speed_min_interval_sec** — для **GET /metrics/speed**: не считать скорость, пока с прошлой выборки прошло меньше этого числа секунд (кламп 2–120).
- **speed_include_server_tcp_rtt** — добавлять в **GET /metrics/speed** поле **`servers_tcp_ms`** (время TCP connect до `host:port` из **`servers`**).
- **speed_tcp_connect_timeout_sec** — таймаут connect для этого списка.
- **observability_bandwidth_probe_enabled** — по умолчанию **`false`**. При **`true`** и **`remote_management_enabled`** можно запросить тяжёлый замер полосы по SSH: **GET /servers/observability?include_bandwidth=true** (поле **`bandwidth_ssh`** у каждой ноды).
- **observability_bandwidth_probe_megabytes** — объём потока **`dd`** с ноды (1–32 MiB, по умолчанию **4**).
- **observability_bandwidth_ssh_timeout_sec** — таймаут SSH для этого замера (сек).
- **api_post_rate_limit_per_minute** — лимит **POST** за 60 с (**429**); **`0`** — выкл. Ключ: IP (и actor, если **`api_post_rate_limit_by_token`**). **X-Forwarded-For** — только при **`api_trust_x_forwarded_for`**.
- **api_post_rate_limit_dangerous_per_minute** — дополнительный лимит на опасные POST; **`0`** — только глобальный.
- **api_dangerous_post_confirm** — требовать явное подтверждение опасных POST (см. env выше).
- **double_vpn_enabled** — Double VPN (WireGuard на хосте → ANet); иначе API **`/double-vpn/*`** → **403**. См. env **`ANET_DOUBLE_VPN*`** и блок в **`switcher.example.toml`**.
- **double_vpn_endpoint** / **double_vpn_endpoint_public** — `host:port` для клиентских `.conf`/QR (LAN и внешний). Один сервер; клиенты с разными Endpoint работают одновременно. В API: **`?endpoint=lan|public`**. Дома удобнее профиль с LAN Endpoint; с LTE/улицы — public.
- **double_vpn_listen_port**, **double_vpn_address**, **double_vpn_iface**, **double_vpn_dns**, **double_vpn_anet_iface**, **double_vpn_lan_iface**, **double_vpn_db**, **double_vpn_data_dir**, **double_vpn_autostart** — порт/подсеть iface, DNS в клиентском conf (default `1.1.1.1,8.8.8.8` если пусто), TUN ANet для NAT, LAN iface для MASQUERADE/`exclude_route_for`, пути SQLite/ключей, автостарт при lifespan. В выдаваемых `.conf`: **MTU 1280**, **AllowedIPs = 0.0.0.0/0** (IPv4-only).
- **double_vpn_host_on_wan** / **`ANET_DOUBLE_VPN_HOST_ON_WAN`** — opt-in **внутри netns контейнера** (или хоста при systemd): процессы свитчера/API через underlay eth0, гости `wg0` → ANet (table **`double_vpn_anet_table`**, default 51821). При Docker bridge маршруты **машины-хоста** и так не трогаются; флаг делит только container netns. Egress-check — **bind** к TUN. **GET /double-vpn/status** → **`host_on_wan`**, **`host_on_wan_ok`**, **`host_on_wan_status`**.
- **double_vpn_fwmark** — mark на `wg0` + table default через underlay gateway (**`double_vpn_lan_iface`**, в Docker обычно **`eth0`**). Без этого ответы LTE-пирам уходят в ANet TUN и handshake срывается (LAN-пиры при этом могут жить). Default **51820**. Check-loop и рестарты anet-client **перепроверяют и чинят** `ip rule`/table, если mark остался, а policy routing пропал.
- **double_vpn_alt_ports** — CSV UDP-портов с **REDIRECT** на **`double_vpn_listen_port`** (default **`443`**). Нужен отдельный WAN DNAT на роутере (напр. UDP 443 → хост:443), если оператор режет нестандартный listen-порт.

### Настройка SSH на хосте свитчера и на серверах

Свитчер подключается к хостам из `servers` (только **IP или имя** из `host:port`) по SSH как пользователь **ssh_remote_user** (часто `root`). Пароль в конфиге не задаётся: используются **ключ** (явный путь или стандартные `~/.ssh/id_*`) и при необходимости **ssh-agent**.

**1. Ключ на машине, где крутится anet-switcher** (тот же пользователь, что в unit, обычно `root`; домашний каталог `/root`):

```bash
sudo mkdir -p /root/.ssh
sudo chmod 700 /root/.ssh
sudo ssh-keygen -t ed25519 -f /root/.ssh/anet_switcher_ed25519 -N ""
sudo chmod 600 /root/.ssh/anet_switcher_ed25519
```

Имя файла может быть любым; в `switcher.toml` укажите его в **ssh_key_path** (например `/root/.ssh/anet_switcher_ed25519`).

**Альтернатива:** не задавать **ssh_key_path** — тогда Paramiko попробует ключи из **ssh-agent** и типичные файлы в `/root/.ssh` (`id_ed25519`, `id_rsa`, …). Для systemd без агента надёжнее задать **ssh_key_path** явно.

**2. Установка ключа на каждый ANet-сервер** — с хоста свитчера, пока есть разовый вход по паролю (или уже настроенный ключ) под пользователем **ssh_remote_user**:

```bash
ssh-copy-id -i /root/.ssh/anet_switcher_ed25519.pub -p 22 root@IP_СЕРВЕРА
```

Замените `root` на **ssh_remote_user**, если он другой. Повторите для каждого IP из `servers` (порт `-p` = **ssh_port**). Утилита при необходимости создаст `~/.ssh` на сервере и допишет ключ в `authorized_keys`.

**3. Проверка входа без пароля** (на хосте свитчера):

```bash
ssh -i /root/.ssh/anet_switcher_ed25519 -o BatchMode=yes -p 22 root@IP_СЕРВЕРА "echo ok"
```

Подставьте **ssh_remote_user** и **ssh_port** как в конфиге. `BatchMode=yes` отключает запрос пароля: если команда прошла, свитчер сможет подключаться тем же способом.

**4. Известные хосты (known_hosts):** при первом подключении код использует политику Paramiko **AutoAddPolicy** (ключ хоста может быть добавлен автоматически). Для строгой проверки заранее выполните с хоста свитчера обычный `ssh …` к каждому серверу и примите fingerprint, либо заполните `/root/.ssh/known_hosts` вручную.

**5. Включение API:** в `switcher.toml` установите **remote_management_enabled = true** и перезапустите `anet-switcher`.

### IPv6 и запись в `servers`

Записи **`servers`** — это строки **`host:port`** для **`client.toml`** и для проверок API. Если **ANet** и ваш SSH принимают литералы IPv6, используйте **квадратные скобки**: **`[2001:db8::1]:8443`**, **`[2001:db8::1]:22`** для порта SSH (поле **`ssh_port`** задаётся одним числом для всех хостов). Для **hostname**, у которого в DNS есть только **AAAA**, резолвинг на стороне свитчера (Python / системный резолвер) должен отдавать адрес, доступный с машины свитчера. Смешанный стек (dual-stack): при нескольких записях для одного имени порядок выбора адреса задаёт ОС — при нестабильном поведении задайте в **`servers`** явный IPv4 или IPv6 в скобках.

## Запуск под systemd

В unit должен вызываться **Python из venv** (не системный `/usr/bin/python3`), иначе не найдутся установленные пакеты.

```bash
sudo cp anet-switcher.service /etc/systemd/system/
# Обязательно поправьте пути под свой каталог (ниже — если проект в /home/user/anet-switcher)
sudo nano /etc/systemd/system/anet-switcher.service
```

В unit задайте:

- **WorkingDirectory** — каталог с `main.py` (например `/home/user/anet-switcher` или `/opt/anet-switcher`).
- **ExecStart** — интерпретатор из venv: `…/anet-switcher/venv/bin/python -m uvicorn main:app --host 127.0.0.1 --port 8765` (см. ниже — **один воркер**).
- **Environment=ANET_SWITCHER_CONFIG** — путь к `switcher.toml`.

**Один процесс uvicorn (обязательно).** Не используйте **`--workers 2`** и больше: корректная работа рассчитана на **один** worker. Состояние живёт в памяти процесса — фоновый цикл проверки VPN и переключений, счётчик переключений вместе с загрузкой с диска, базовая линия для **GET /metrics/speed**, кэш GitHub для **GET /updates/check**, слот и статус **POST /updates/apply**. При нескольких воркерах запросы распределяются между процессами → рассинхрон, гонки и «потерянный» прогресс apply. По умолчанию у uvicorn без **`--workers`** поднимается один процесс; при желании можно явно указать **`--workers 1`**.

Пример для установки в домашний каталог:

```ini
WorkingDirectory=/home/user/anet-switcher
Environment=ANET_SWITCHER_CONFIG=/home/user/anet-client/switcher.toml
ExecStart=/home/user/anet-switcher/venv/bin/python -m uvicorn main:app --host 127.0.0.1 --port 8765 --workers 1
```

Далее:

```bash
sudo systemctl daemon-reload
sudo systemctl enable anet-switcher
sudo systemctl start anet-switcher
```

Свитчер должен запускаться **после** `anet-client` (в unit указано `After=anet-client.service`). Для перезапуска anet-client сервис должен иметь права на `systemctl restart anet-client` (в примере unit — запуск от root).

## Тесты и качество кода

Предпочтительно **[uv](https://docs.astral.sh/uv/)**:

```bash
uv sync --group dev
pre-commit install   # опционально
uv run ruff check .
uv run ruff format .
uv run mypy
uv run pytest
```

Без uv: `pip install -r requirements.txt -r requirements-dev.txt && pytest` (пинны экспортируются из **`pyproject.toml`** / **`uv.lock`**).

Покрывают события, `failover_policy`, `client_runtime` / `server_runtime`, dry-run migrate и API smoke. CI — **`.github/workflows/ci.yml`** (ruff + mypy + pytest). См. также **[CONTRIBUTING.md](../CONTRIBUTING.md)**.

## Docker

Локально (свитчер + клиент в одном контейнере). **Prebuilt-образ в registry не поставляется**: на хосте собираете сами из **релизного** дерева (`Dockerfile`, `docker compose build` / `up --build`). Не собирайте боевой образ с ветки `master`/`main`.

1. Скопируйте конфиги в **`./data/`** (`switcher.toml`, `client.toml`, ключи).
2. **`docker compose up -d --build`** — см. корневые **`Dockerfile`**, **`docker-compose.yml`**.
3. Сеть: **bridge** (без **`network_mode: host`**). ANet TUN и `wg0` только в **netns контейнера** — маршруты хоста не меняются. Publish: **TCP 8765** (API/UI), **UDP** listen WG — host и container port из **`ANET_DOUBLE_VPN_PORT`** (default **51820**; задайте в **`.env`** рядом с compose). Опц. alt UDP **443**. В override с другим набором портов: **`ports: !override`**, иначе compose склеит publish с базовым файлом. Нужны **`NET_ADMIN`**, **`/dev/net/tun`**. Образ ставит **`wireguard-tools`**. LAN return-path после ANet `/1` — **`docker_lan_routes`**.
4. **`client.toml` на Docker bridge.** На systemd/host-network LAN хоста on-link и сам выигрывает у ANet `/1`. В bridge on-link только docker-сеть контейнера, поэтому ответы на адреса домашней LAN (API/UI, SSH к LAN-хостам) уходят в TUN, пока клиент не поставит bypass. Штатный путь — **`docker_lan_routes`** (узкий `/24` из endpoint). Если образ ещё без этого фикса (например **0.10.0**), добавьте LAN-префикс хоста в **`exclude_route_for`** локального **`client.toml`**, например `"192.168.1.0/24"`, и перезапустите anet-client. **`POST /servers/config/apply-client`** merge'ит LAN excludes из текущего файла и endpoint (см. **`lan_excludes`** в ответе). Update: **`scripts/update-docker-switcher.sh`** синхронизирует **`ANET_DOUBLE_VPN_PORT`** с **`double_vpn_listen_port`**, чинит **`ports: !override`**, LAN health по private IP хоста (hairpin не валит update).
5. В контейнере **`ANET_CLIENT_RUNTIME=process`**. Double VPN: **`ANET_DOUBLE_VPN=1`**, опц. **`ANET_DOUBLE_VPN_AUTOSTART=1`**. **`double_vpn_endpoint`** / public = **IP или DNS хоста** + published port (не IP контейнера). Underlay в контейнере — **`eth0`** (`probe_via_iface` / `double_vpn_lan_iface`).
6. Кабинет: **`http://<host>:8765/ui/`**. После подъёма ANet (`/1` уже в контейнере) проверяйте LAN URL, не только `127.0.0.1`.
7. Миграция со старого host-mode: `docker compose down`; на хосте не должно остаться **`wg0`** / **`wg-quick@wg0`**; новый compose; обновить Endpoint в клиентских `.conf`.

Обновление свитчера в Docker: **`scripts/update-docker-switcher.sh vX.Y.Z`** (checkout тега, compose build/up, проверка localhost и LAN `/health`). Вручную: новое релизное дерево, сохранить **`docker-compose.override.yml`**, снова **`docker compose up -d --build`**. **`POST /updates/apply`** обновляет бинарники **ANet**, не образ/код свитчера.

Удалённые ноды: **`server_runtime=docker`** (или миграция **`POST /servers/migrate-to-docker`**). Compose-шаблон — **`deploy/anet-server/`** (отдельный продукт; у remote server свой compose, часто host network для TUN сервера). Бинарь и **`server.toml`** на хосте ноды; контейнер монтирует их (обновление = SFTP бинарника + compose restart).

## API

- **GET /** — кратко о сервисе; поля **`ui`**, **`docs`**, **`events`**.
- **GET /health** — для проверки живости (healthcheck).
- **GET /updates/check** — тег из файлов **anet_client_version_file** / **anet_server_version_file** (серверы по SSH) сравнивается с последним релизом на GitHub; нет файла или пустая строка → `update_required: true` для компонента. Поле **`update_required`** в корне: `true` / `false` / `null` (если проверка не настроена или есть ошибки/GitHub недоступен). Расширенная диагностика без раздувания ответа по умолчанию: **`GET /updates/check?include_diagnostics=true`** — объект **`diagnostics`** (кэш GitHub, URL `releases/latest`, возраст кэша, флаг «ответ из кэша», настроен ли токен API без его значения, разбор semver для тегов клиента, опционально **`mtime`/`size`** файла тега клиента; по серверам при SSH-проверке — **`remote_read_ms`**, **`tag_parse`**).
- **POST /updates/apply** — скачать релиз с GitHub и обновить бинарники + файлы тегов (**`client.toml` / `server.toml` не меняются**). Тело JSON: **`target`**: `client` | `servers` | `both` (по умолчанию `both`); **`version`**: `latest` или тег (`v0.5.1` / `0.5.1`); **`hosts`**: `null` или список IP/имён хостов из **`servers`** — для `servers` и `both`; **`background`**: `true` — ответ **202**, работа в фоне (параллельно можно смотреть **GET /updates/apply/status**). **В процессе одного apply (синхронного или фонового) второй запрос — 409** («обновление уже выполняется»), в том числе смесь sync + background. По умолчанию **`background`: false** — синхронный ответ **200**/**500** с полным результатом. Без **`updates_apply_enabled`** — **403**. Для серверов нужны **`remote_management_enabled`** и SSH; иначе **403** / ошибка по контексту. После успешного apply кэш ответа GitHub для check сбрасывается.
- **GET /updates/apply/status** — снимок прогресса фонового apply: **`running`**, **`phase`**, **`message`**, **`tag`**, **`servers_total`** / **`servers_done`**, **`current_host`**, **`sftp_transferred`** / **`sftp_total`**, **`started_at`** / **`finished_at`**, итог в **`result`** после завершения; **`slot_busy`** — занят ли глобальный слот apply (в т.ч. во время **синхронного** POST). См. раздел **«Один процесс uvicorn»** при запуске под systemd — тот же процесс обслуживает весь сервис.
- **GET /client/stats** и **GET /stats** (одинаковый ответ) — статистика трафика клиента на Ubuntu, если задан **`client_stats_file`** и/или **`client_stats_network_iface`** (счётчики из **`/proc/net/dev`**). JSON: **`ok`**, **`collected_at`**, **`sources`** (`file`, `network_iface`), при ошибках частичного источника — массив **`errors`**. Без настроенных источников **`ok`: false** и подсказка в **`errors`**. Внутренний Unix IPC **anet-client** не используется: источники — файл / iface; для failover — egress и handshake (см. выше).
- **GET /metrics/speed** — скорость по туннелю: производная **`rx_*`** / **`tx_*`** в байт/с и Мбит/с по тем же источникам, что и **GET /client/stats**; между запросами хранится предыдущий снимок (минимальный интервал — **`client_stats_speed_min_interval_sec`**). Поля **`ready`**, **`rx_mbps`**, **`tx_mbps`**, **`interval_sec`** и т.д. по каждому источнику. После переключения сервера или перезапуска клиента базовая линия сбрасывается. Опционально **`servers_tcp_ms`** — время установки TCP до каждого адреса из **`servers`** (**`speed_include_server_tcp_rtt`**).
- **GET /status** — текущее состояние свитчера: `current_server`, `egress_ip`, `server_ip`, `anet_ok`, `egress_ok`, `last_check_at`, `last_switch_at`, `switches_count`, `last_error`, **`switch_history`** (если **`state_switch_history_max` > 0**, default 20), **`flap`** / **`flap_count`** / **`last_flap_at`** (round-trip A→B→A в окне ~15 мин), **`failover_policy`**, **`double_vpn_enabled`**, **`docker_lan_routing`** (Docker bridge LAN return-path), а также из текущего конфига **`single_server`** и **`can_switch`** (`can_switch` = false при одном сервере или при **`client_native`**). Добавлено **`local_anet_client`**: наличие бинарника **`anet-client`**, **`client.toml`**, ключей и тега версии на машине свитчера; поле **`needs_local_client_setup`** подсказывает, что для полного сценария без ручной установки клиента стоит вызвать **POST /servers/bootstrap/stack**. При заданном пути персистентности (по умолчанию — JSON рядом с каталогом `switcher.toml`, см. **`state_persistence_path`**) счётчик и время последнего переключения восстанавливаются после рестарта процесса. Объект **`speed`** (тот же снимок, что **GET /metrics/speed**: `sources`, `rx_mbps` / `tx_mbps`, `servers_tcp_ms` при **`speed_include_server_tcp_rtt`**) добавляется только с **`GET /status?include_speed=true`** — по умолчанию ответ ближе к прежним версиям API (только состояние свитчера + **`local_anet_client`**).
- **GET /events** — история событий: `{ "events": [ { "at", "kind", "ok", "detail" }, … ], "history_max": N, "persisted": bool }` (новые сверху). По умолчанию из **SQLite** (`event_persist_path`, до **`event_persist_max`** строк — переживает рестарт). Query: **`limit`**, опц. **`kind`**. Если персист выключен (`event_persist_path = ""`) — in-memory кольцо **`event_history_max`** (после рестарта пустое). Виды: **`switch`**, **`align_egress`**, **`single_server_restart`**, **`apply`**, **`bootstrap`**, **`bootstrap_stack`**, **`configure`**, **`apply_client`**, **`migrate_to_docker`**, **`double_vpn`**, **`double_vpn_peer`**. Параллельно события уходят JSON POST на **`event_webhook_urls`** (если заданы; без секретов в `detail`). Под обычным **`api_auth`**, если включён.
- **GET /ui/** — веб-кабинет (статика из **`web/dist`**): dashboard, servers, updates, bootstrap, configure, migrate, Double VPN (если **`double_vpn_enabled`**). Auth — те же Bearer/Basic.
- **Double VPN** (при **`double_vpn_enabled`** / **`ANET_DOUBLE_VPN`**; иначе **403**): outer WireGuard в **netns контейнера** (Docker bridge) или на машине при systemd; NAT на ANet TUN. Нужны **`wireguard-tools`**, **`NET_ADMIN`**. На remote ANet-нодах WG не ставится. **`GET /status`** → **`double_vpn_enabled`**. Раздел UI **Double VPN**.
  - Топология: клиенты → published UDP → **`wg0`** → MASQUERADE на **`double_vpn_anet_iface`** и при необходимости на **`double_vpn_lan_iface`** (`exclude_route_for`). **`Endpoint`** в `.conf` = адрес **хоста** + порт compose (**`double_vpn_endpoint`** / **`_public`**). При **`double_vpn_host_on_wan`**: в container netns main → underlay eth0; гости → ANet table; fwmark replies → eth0.
  - Ответы WG: **`double_vpn_fwmark`** + table via LAN/eth0; heal при check и после restart клиента. Опц. **`double_vpn_alt_ports`** (REDIRECT) + publish UDP на хосте / DNAT на роутере.
  - **GET /double-vpn/status** — iface, port, endpoints, peers, **`host_on_wan*`**, **`endpoint_routing_ok`** / **`endpoint_routing_status`** / **`endpoint_routing_alert`** (mark без rule/table — LTE handshake).
  - **POST /double-vpn/start** / **stop** — iface + NAT + fwmark/alt-port. Перед Docker: **`systemctl disable --now wg-quick@wg0`** на хосте (не оставлять host `wg0`).
  - **GET/POST /double-vpn/peers** — список / создать peer (one-shot **`private_key`** + **`preshared_key`**).
  - **GET /double-vpn/peers/{id}/config?endpoint=lan|public** — `.conf` с LAN или публичным Endpoint; у импортированных peers без private_key — **400** (клиентский файл уже есть).
  - **GET /double-vpn/peers/{id}/qr?endpoint=lan|public** — PNG QR. В UI — переключатель LAN / Public.
  - **DELETE /double-vpn/peers/{id}** — revoke + `wg set peer … remove`.
  - **POST /double-vpn/import** — импорт серверного **`wg-quick`** conf (`conf_path` или `conf_text`, опционально **`replace_peers`**): server key + peers (pubkey/PSK/AllowedIPs). Клиентские `.conf` **не меняются**. В ответе **`suggested_toml`** (address/port) — **вручную** перенесите в **`switcher.toml`** вместе с **`double_vpn_endpoint`** (и при необходимости **`double_vpn_endpoint_public`**) до **start**.
  - Автостарт: **`double_vpn_autostart`** / **`ANET_DOUBLE_VPN_AUTOSTART`**. События: **`double_vpn`**, **`double_vpn_peer`**.
- **GET /servers/status** — статус всех серверов из конфига: для каждого — проверка ANet (handshake) и SSH (баннер), время в мс. Аналог скрипта check_servers.py. При underlay-пробах в корне **`probe_via_iface`**: ANet/SSH — `SO_BINDTODEVICE` / source IP; ICMP — **icmplib** с `source=` IPv4 iface (не системный `ping`). У ноды **`reachable`** = ANet или SSH (ICMP не влияет). Диагностика: **`include_diagnostics=true`** — у ноды **`diagnostics`** (`parsed_host`, порты, **`resolved_ipv4`**, опц. **`ssh_banner_preview`**, **`probe_via_iface`**). **`include_icmp=true`** — поле **`icmp`** (`ok`/`ms`/`message`/`soft`); нет echo → `ok: null`, `filtered: true` (часто на VPS); без `CAP_NET_RAW` — `ok: null` (в Docker fat-container **`NET_RAW`** уже в compose).
- **GET /servers/observability** — единый снимок: тот же список **`servers`**, плюс **`collected_at`**; при **`include_speed=true`** — **`speed`** (TCP RTT при **`speed_include_server_tcp_rtt`** тоже с underlay). Параметры: **`include_icmp`** (default **true**, icmplib), **`include_speed`**, **`include_diagnostics`**, **`include_bandwidth`** — при **`observability_bandwidth_probe_enabled`** + remote SSH → **`bandwidth_ssh`**.
- **GET /servers/config/status** — при **`anet_server_configure_enabled`**: путь к БД, число **`server_templates`**, **`client_templates`**, **`host_groups`**, привязок, ссылки **`anet_upstream_server_toml_ref`** / **`anet_upstream_client_toml_ref`** на схемы в [anet](https://github.com/ZeroTworu/anet).
- **GET /servers/config/audit** — последние записи журнала **`apply_audit`** в SQLite: **`configure`**, **`bootstrap`**, **`apply_client`** (поля **`at`**, **`kind`**, **`ok`**, **`detail`**). Параметр **`limit`** (1–500, по умолчанию 100).
- **GET /servers/config/host-groups** — список групп (**`id`**, **`name`**, **`member_count`**).
- **POST /servers/config/host-groups** — тело **`{ "name" }`**: создать группу (**409**, если имя занято).
- **DELETE /servers/config/host-groups/{name}** — удалить группу и участников (**404**, если нет).
- **GET /servers/config/host-groups/{name}** — участники группы (**`members`**: список хостов).
- **PUT /servers/config/host-groups/{name}/members** — тело **`{ "hosts": ["ip", ...] }`**: полная замена состава; каждый хост должен входить в **`servers`** (**400** при лишних хостах, **404** если группы нет). Пустой **`hosts`** очищает группу.
- **POST /servers/config/import/server** — тело **`{ "host", "template_name"?, "remote_path"? }`**: **`cat`** удалённого **`server.toml`** по SSH → шаблон сервера в SQLite (нужны **`remote_management_enabled`** и хост из **`servers`**).
- **POST /servers/config/import/client** — тело **`{ "template_name"?, "path"? }`**: локальный **`client.toml`** → **`client_templates`** (путь по умолчанию — **`client_toml_path`**). В ответе **`client_toml_format`**: флаги `has_servers_dsn` / `has_legacy_address` и мягкие **`warnings`** (шаблон без `[[servers]]` не отвергается).
- **GET /servers/config/client-templates** — список шаблонов **`client.toml`**.
- **GET /servers/config/client-templates/{name}**, **POST** (тело как у ручного шаблона), **DELETE** — CRUD для **`client_templates`**.
- **POST /servers/config/apply-client** — тело **`{ "template_name", "dry_run"?: false, "restart"?: true }`**: шаблон из SQLite проверяется как **TOML**, затем запись в **`client_toml_path`**; **merge LAN** в **`exclude_route_for`** (префиксы из текущего файла + `/24` из **`double_vpn_endpoint`** / **`docker_lan_cidrs`**) — ответ **`lan_excludes`**. Если нет **`[[servers]]`**, свитчер **допишет** их из **`servers`** (**`servers_ensured`**). При **`restart`: true** — restart **`anet_service_name`** + heal docker_lan/fwmark/host_on_wan. Тот же глобальный слот (**409**). **`dry_run`: true** — **`rendered_preview`** + **`client_toml_format`**. Аудит — **`GET /servers/config/audit`**.
- **GET /servers/config/templates** — список шаблонов (имя, id, размер тела, `updated_at`).
- **GET /servers/config/templates/{name}** — полный текст шаблона по имени.
- **POST /servers/config/templates** — тело **`{ "name", "body" }`**: создать или обновить шаблон.
- **DELETE /servers/config/templates/{name}** — удалить шаблон (**409**, если есть привязки).
- **GET /servers/config/bindings** — привязки **host → template** и JSON-оверрайды (длина).
- **POST /servers/config/bindings** — тело **`{ "host", "template_name", "overrides"?: объект или строка JSON }`**: сохранить привязку (`host` должен входить в **`servers`** как часть `host:port`).
- **DELETE /servers/config/bindings/{host}** — снять привязку.
- **POST /servers/configure** — сгенерировать **`server.toml`** из шаблона (из привязки или **`template_name`** на этот вызов), подстановка плейсхолдеров как у bootstrap (см. **`overrides`**: **`anet_listen`**, **`network_*`**, **`placeholders`**, …). Перед SFTP: синтаксис **TOML** и лёгкая **семантика** ANet (`[server].quic_bind_to`, `[crypto]`, `[network]`); на ноде перед заменой текущий файл копируется в **`{remote_server_toml}.anet-switcher-prev`** (если файл уже был). После **`restart`**: при ошибке **`systemctl restart`** выполняется попытка **отката** файла из **`.anet-switcher-prev`** и повторный **`restart`** (в ответе по хосту: **`rolled_back_file`**, **`restart_after_rollback_*`**). Тело: **`hosts`**: `null` — все привязанные; иначе список из **`servers`**; либо **`host_group`** (одна группа), либо **`host_groups_any`**: массив имён групп — **объединение** участников (один хост может входить в несколько групп); только с **`hosts`: null**; не сочетать **`host_group`** с **`host_groups_any`** и не сочетать с явным **`hosts`**. Без **`template_name`** — только хосты с привязкой в БД. С **`hosts`** и группой / группами одновременно — **400**. При неизвестном имени в **`host_groups_any`** — **400** и **`missing_groups`**. **`dry_run`**: только **`rendered_preview`**. Слот как у apply/bootstrap (**409**). Журнал: **GET /servers/config/audit**.
- **POST /servers/bootstrap** — первичная установка **anet-server** по SSH: zip с GitHub, каталог, бинарник, **`anet.tag`**, **`server.toml`**, unit, **`daemon-reload`**, **`enable`**, **`start`**. Встроенный **`server.toml`**: TLS и ключи на **свитчере**, при заданном **`anet_server_config_db`** — запись шаблона и привязки в SQLite и заливка через **`run_configure`** (без **openssl** на ноде). Тело: **`host`** / **`hosts`**; **`version`**; **`anet_listen`**; **`if_present`**; **`dry_run`**; **`write_client_toml`**, **`client_address`**; **`bootstrap_server_template_name`**, **`bootstrap_client_template_name`** (только один хост). Ответ: **`server_template_name`**, **`config_db_persisted`**, **`client_fingerprint`**, **`server_public_signing_key`**, **`client_toml_written`**, **`client_template_name`**. Нужны **`anet_server_bootstrap_enabled`** и **`remote_management_enabled`**; слот как у **POST /updates/apply** (**409** при занятости). Подробности — **[bootstrap.md](bootstrap.md)**.
- **POST /servers/bootstrap/stack** — цепочка для хоста, где ещё нет ключа свитчера в **`authorized_keys`** и/или на машине свитчера не установлен **anet-client**: по желанию скачать клиент с GitHub (**`install_local_client`**, **`force_local_client_reinstall`**), по паролю добавить **`ssh_key_path.pub`** на ноду (**`install_pubkey_with_password`**, **`ssh_password`** — аналог **`ssh-copy-id`**), дописать строку в **`servers`** в **`switcher.toml`** (**`append_servers_entry`**, **`servers_entry`** или **`ssh_host`** + порт из **`anet_listen`**), затем тот же bootstrap, что **POST /servers/bootstrap** (результат в **`bootstrap`**, шаги в **`steps`**). Нужны **`anet_bootstrap_credentials_enabled`**, **`anet_server_bootstrap_enabled`**, **`remote_management_enabled`**; тот же слот (**409**). **`dry_run: true`** — без записей: план и объект **`local_anet_client`**. Ошибка allowlist — **`400`**, поле **`bootstrap.error_code`** = **`host_not_allowlisted`**. Подробнее — **[bootstrap.md](bootstrap.md)**.
- **POST /servers/configure/rollback** — откат **`server.toml`** из **`{path}.anet-switcher-prev`** на выбранных хостах; тело **`{ "hosts", "restart" }`**. Нужны configure + remote mgmt. Событие **`configure_rollback`**; запись в audit с **`actor`**.
- **POST /servers/migrate-to-docker** — тело **`{ "hosts": null | [...], "dry_run"?: false, "install_docker"?: false }`**: миграция ноды с systemd на Docker Compose (бэкап, stop unit, compose up, disable unit, **`host_runtime=docker`**); при сбое — откат. Probe проверяет **`docker`** и **`docker compose`**. Без них — ошибка **`docker_or_compose_missing`**, либо **`install_docker: true`** (Ubuntu/Debian: apt CE/compose-plugin или `docker-compose-v2`). Слот как у apply (**409**). Событие **`migrate_to_docker`**.
- **GET /backup/manifest** / **GET /backup** — список и zip локальных артефактов (`switcher.toml`, state, SQLite, опционально `client.toml`). **SSH-ключи не входят**. Скрипт: **`scripts/backup-switcher.sh`**.
- **POST /servers/restart** — по SSH: restart anet-server (systemd или `docker compose` по **`runtime`** хоста) на всех или выбранных хостах из `servers`.
- **POST /servers/exec** — одна команда на нескольких хостах: тело `{"command": "..." | ["argv", ...], "hosts": null | ["ip", ...]}`. Логируется. Учитывается **ssh_exec_allowed_prefixes**, если задан.
- **POST /servers/{host}/stop** | **/start** | **/restart** — `systemctl stop|start|restart` на указанном хосте (хост должен входить в `servers` как `host:port`).
- **POST /servers/{host}/exec** — выполнить команду на одном сервере: тело `{"command": "строка" | ["argv0", ...]}`, stdout/stderr и `exit_code` в ответе.
- **POST /switch** — принудительно переключить на следующий сервер по round-robin и перезапустить anet-client. При одном сервере в `servers` — **400** (переключать некуда). При **`failover_policy=client_native`** — **400** (принудительная смена endpoint отключена).
- **GET /docs** — Swagger UI.

Удалённое управление требует **remote_management_enabled = true** в конфиге (или `ANET_REMOTE_MANAGEMENT=1`), SSH-доступ с машины свитчера до хостов из `servers`, ключ или agent. Для неизвестных хостов используется политика Paramiko **AutoAddPolicy** (ключи лучше заранее добавить в `known_hosts`). **Bootstrap** может нацеливаться на хосты вне **`servers`** — ограничивайте **`anet_server_bootstrap_host_allowlist`** и **HTTP-авторизацию API**.

По умолчанию API слушает `127.0.0.1:8765` (только localhost).

Если включена **`api_auth_enabled`** (или `ANET_API_AUTH`), для всех маршрутов кроме **`/`**, **`/health`**, **`/openapi.json`**, **`/docs`**, **`/redoc`** и их вложенных путей (статика Swagger) требуется **либо** совпадение **`api_bearer_token`** с заголовком **`Authorization: Bearer …`** или **`X-API-Key: …`**, **либо** пара **`api_basic_user`** / **`api_basic_password`** в **Basic**. Можно настроить оба способа — проходит любой. Если авторизация включена, но не задан ни токен, ни пользователь+пароль Basic, ответ **503**. Дополнительные пути без проверки — список **`api_auth_public_extra_paths`** (точное совпадение пути).

Опционально **`api_post_rate_limit_per_minute`** / **`api_post_rate_limit_dangerous_per_minute`** — скользящее окно **60 с**; **429** + **`retry_after_sec`**. Auth middleware выполняется **раньше** rate-limit (ключ может включать actor). Опасные POST при **`api_dangerous_post_confirm`** — **400** `confirm_required`, пока нет подтверждения.

## Поведение

- В фоне раз в `check_interval_sec` секунд:
  1. Читается текущий endpoint из `client.toml` (первый `[[servers]].dsn` → `host:port`, иначе `[main] address`).
  2. Проверяется ANet handshake до этого адреса (по ключам из того же toml).
  3. Запрашивается текущий внешний IP по `egress_check_url` и сравнивается с IP текущего сервера (резолв хоста).
- Если сработали основания по **`failover_policy`** (см. выше) и пройдены streak/grace (для mismatch и joint ANet+egress fail; для joint — ещё retry egress): при **`egress_first`** / **`switcher_full`** и **нескольких** адресах в `servers` сначала ищется сервер с IP = фактический egress (типичный случай после native `[[servers]]` failover клиента) — endpoint в `client.toml` выравнивается на него; при живом ANet restart не делается. Если egress не из пула — следующий round-robin + restart. При **`client_native`** (или одном сервере) — только restart без смены endpoint.
- Перезапуск без смены endpoint — не чаще чем раз в ~90 с.

Для отказоустойчивости при сбоях одной ноды в конфиге лучше указывать **как минимум два** разных сервера в `servers` (кроме режима **`client_native`**, где failover ведёт сам клиент).

## Особенности реализации

- **Один сервер в `servers`**: round-robin невозможен; при срабатывании условий переподключения — только перезапуск `anet-client` без смены endpoint в `client.toml` (см. интервал выше). В **GET /status** поля **`single_server`** / **`can_switch`** / **`failover_policy`** отражают это по текущему конфигу.
- **События**: модуль **`events`** + **`event_persist`** (SQLite) + опциональные webhooks; см. **GET /events**.
- **Скорость туннеля**: см. **GET /metrics/speed**; нужны те же **`client_stats_*`**, что для **GET /client/stats**. После **POST /switch**, автоматического round-robin и перезапуска при одном сервере накопленная база для скорости обнуляется.
- **Персистентность**: при заданном **`state_persistence_path`** (если в TOML не указан — по умолчанию файл **`anet-switcher-state.json`** в том же каталоге, что и `switcher.toml`) в JSON сохраняются **`switches_count`**, **`last_switch_at`** и кольцо **`switch_history`** (default **`state_switch_history_max` = 20**). Пустой **`state_persistence_path`** отключает запись. События **GET /events** — отдельно в **`event_persist_path`** (SQLite, default рядом).

## Безопасность

- Не держите API свитчера открытым в интернет: в unit по умолчанию `--host 127.0.0.1`.
- При выставлении API на не-localhost интерфейс включите **`api_auth_enabled`** и задайте **`api_bearer_token`** и/или **Basic** в TOML (или переменные **`ANET_API_*`**). **mTLS** (проверка клиентского сертификата) в коде приложения не поднимается — типичный вариант: **nginx** / **Caddy** перед uvicorn с `ssl_verify_client` и проксированием на loopback.
- **POST /updates/apply** опасен при утечке доступа к API: меняет бинарники и перезапускает сервисы. Держите **`updates_apply_enabled = false`**, пока явно не нужно; комбинируйте с привязкой API к localhost.
- **POST /servers/bootstrap** пишет на произвольные (по политике allowlist) ноды по SSH: держите **`anet_server_bootstrap_enabled = false`**, задавайте **allowlist**, **api_auth_enabled** и не публикуйте API в интернет без прокси.
- **POST /servers/bootstrap/stack** передаёт пароль SSH в теле JSON: держите **`anet_bootstrap_credentials_enabled = false`**, пока не нужно; вызывайте только по **HTTPS** или из приватной сети; не логируйте тело запроса на прокси.
- **POST /servers/configure** и CRUD **`/servers/config/*`** меняют **`server.toml`** на нодах из **`servers`** по данным SQLite — держите **`anet_server_configure_enabled = false`**, пока не нужно; не храните секреты в шаблонах в git, ограничьте доступ к файлу БД на диске.
- **Double VPN**: UDP-порт WireGuard (**`double_vpn_listen_port`**, и при использовании — порты из **`double_vpn_alt_ports`**) слушает/принимает на хосте; доступ из интернета — только если вы сами сделали DNAT/firewall на роутере. **`double_vpn_endpoint_public`** лишь подставляется в клиентский `.conf`, порт сам не открывает. Управление peers / start-stop — через API с **`api_auth`**. Ключи в **`double_vpn_data_dir`** / SQLite — права только у root. Держите **`double_vpn_enabled = false`**, пока не нужно.
- Конфиг и client.toml содержат чувствительные данные — права доступа только у root/нужного пользователя.
- Для перезапуска anet-client сервис запускается от root; при необходимости можно вынести вызов `systemctl` в отдельный helper с правами (sudoers).
