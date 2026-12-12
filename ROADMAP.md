# Roadmap — ANet Switcher

Краткий план развития. **Что уже есть в продукте** — в **[docs/manual.md](docs/manual.md)**, **`switcher.example.toml`** и кратком **[README.md](README.md)** (не дублируем здесь длинными списками).

| | |
|--|--|
| **Платформа** | Ubuntu Server, **systemd**, один процесс **uvicorn** (`--workers 1`) — см. **docs/manual.md**. |
| **Установка** | **`scripts/install-ubuntu.sh`** — см. **README** и **docs/manual.md**. |
| **ANet ≥0.7** | Сделано: `[[servers]]`/`dsn`, frag-handshake, автодописывание блоков, API `host:port`. |
| **События / failover** | Сделано: webhooks + **GET /events** (SQLite-персист + in-memory fallback); **`failover_policy`**; grace/streak (mismatch **и** joint ANet+egress fail) + retry egress перед RR; **align_egress**; **`switch_history`** (default 20) + **flap** в **GET /status**/UI. |
| **Метрики / обогащение** | Сделано: **`GET /status`**, **`/servers/status`**, **`/client/stats`**, **`/metrics/speed`** — без Unix IPC клиента. Пробы пула с underlay **по умолчанию** (`probe_via_iface` / lan / `eth0`; `off` — default route); ICMP через **icmplib** (без бинаря `ping`, нужен `CAP_NET_RAW`); egress-check через TUN + кэш DNS hostname при блипах. |
| **Docker / UI** | Сделано: fat-container на **bridge** (без host network; publish API/WG); LAN return-path RFC1918 через underlay (`docker_lan_routes`, heal после ANet `/1`); update **`scripts/update-docker-switcher.sh`**; remote **`server_runtime`** + migrate; **`scripts/migrate-host-to-docker.sh`**; кабинет **`/ui/`**. |
| **Rate limit / confirm** | Сделано: лимит POST по IP и по токену; отдельный лимит на опасные пути; опциональный **`api_dangerous_post_confirm`**. |
| **Бэкап** | Сделано: **`GET /backup`**, **`GET /backup/manifest`**, **`scripts/backup-switcher.sh`**. |
| **Аудит / configure** | Сделано: поле **actor** в audit; семантическая проверка server.toml; **`POST /servers/configure/rollback`**. |
| **Double VPN** | Сделано (v1): WG в **container netns** → NAT на ANet; peers / PSK / `.conf`+QR; LAN+public Endpoint (= адрес хоста + publish); **`POST /double-vpn/import`**; API + UI. LTE: **fwmark** → eth0 контейнера + **heal** rule/table (D.12); опц. **`double_vpn_alt_ports`**; opt-in **`double_vpn_host_on_wan`** (split внутри netns). |
| **Тесты / качество** | Сделано: pytest + ruff/mypy в CI; floor **`--cov-fail-under=52`** (~54%); mocked **`main`**/`checker`; **`FakeRemote`** (`tests/ssh_fakes.py`) для remote_ssh / configure / bootstrap / updates_apply / migrate. |

Failover и обогащение API опираются на **egress IP**, **ANet handshake**, **`/proc/net/dev`** / опциональный JSON (**`client_stats_*`**). Unix-socket IPC **anet-client** в план не входит: у upstream нет стабильного контракта, а текущий контур закрывает сценарии. Имеет смысл снова смотреть только если у ANet появится документированный IPC **и** обнаружится реальный gap.

**`api_auth`** — не пункт roadmap: достаточно включить в конфиге / env при выходе API за доверенный LAN (см. **SECURITY.md**).

---

## Дальше (по желанию)

| # | Тема | Кратко |
|---|------|--------|
| D.1 | **Double VPN multi-iface** | Несколько WG-интерфейсов / профилей на одном хосте (сейчас один `wg0`-контур). |
| D.2 | **Double VPN провайдеры** | Абстракция провайдера за пределами WireGuard (другой outer tunnel), без ломки текущего API peers/`.conf`. |
| D.5 | **Split tunnel (оба слоя)** | Раздельная маршрутизация: часть префиксов (LAN, локальные/региональные сети, выбранные сервисы) — через underlay/WAN, остальной трафик — через double VPN. **Слой B** (bridge): профили/списки поверх уже существующего `exclude_route_for` + LAN MASQUERADE. **Слой A** (клиент): опциональный `AllowedIPs` в выдаваемых `.conf`/QR (глобально и per-peer). Согласовать DNS со схемой; UI-редактор списков — по желанию позже. |
| O.1 | **ICMP soft-сигнал** | Сейчас ICMP через **icmplib** с underlay; на многих VPS echo режут → `ok: false` / «нет ответа» при живых ANet/SSH. Различать **filtered** vs down; в **`/servers/status`** / observability / UI не красить ноду как недоступную только из‑за ICMP; опц. выкл. ICMP по умолчанию или отдельный вес сигнала. |
| O.2 | **apply-client и LAN на bridge** | **`POST /servers/config/apply-client`** пишет шаблон целиком в **`client.toml`**. Без LAN-префикса в **`exclude_route_for`** (и до выката **`docker_lan_routes`**) сносит обход, и published API/UI с LAN снова уходят в ANet `/1`. Варианты: merge/preserve LAN excludes; предупреждение / dry-run hint; автодопись префикса из **`double_vpn_endpoint`** / **`docker_lan_cidrs`** при Docker bridge. |
| O.3 | **fwmark heal после restart клиента** | `restart_anet_client` сейчас reapply **`docker_lan`** / **`host_on_wan`**, но **не** `maybe_reapply_wg_endpoint_routing`. LTE return-path может лежать до следующего check-loop (в т.ч. после apply-client). Вызывать тот же heal, что в `_heal_double_vpn_routing`. |
| O.4 | **host_on_wan needs_reapply** | В **`host_on_wan_status`**: при пустой ANet-table / missing `from <subnet>` rule бывает `ok=false` и `needs_reapply=false` — heal не стартует. Включить table/`from` в условие needs_reapply. |
| O.5 | **Compose ports !override / sync listen** | Без **`ports: !override`** склейка оставляет лишний publish **51820**; update-скрипт только WARN. Плюс: listen из TOML vs publish из `.env` могут разъехаться; alt **443** REDIRECT без publish UDP — silent no-op. Авто-правка override / fail update / документированный sync. |
| O.6 | **docker_lan_cidrs по уже домашнего LAN** | Default RFC1918 (`10/8`, `172.16/12`, `192.168/16`) шире нужного: частные префиксы, которые должны идти в ANet, уходят в underlay. Prefer узкий CIDR (из endpoint / конфига); heal после появления `/1`, не только через 0.3s после start процесса. |
| O.7 | **update-script LAN health** | **`update-docker-switcher.sh`**: host для LAN `/health` берётся из **`double_vpn_endpoint`** — public DNS / hairpin может завалить update на живом сервисе. Проверять явный LAN IP / fallback на `hostname -I` / не hard-fail на hairpin. |
| Q.3 | **Coverage глубже** | Ещё mocked маршруты / check-loop в **`main`**; `run_bootstrap` e2e; **`ssh_password_auth`** / **`bandwidth_ssh`**; поднимать floor ступенями при стабильном запасе. |

---

## Как вести файл

1. Реализовали пункт → описание в **docs/manual.md** / **`switcher.example.toml`** → строку из таблиц выше обновить.
2. Крупные эпики — отдельные **issues**; здесь одна строка-напоминание.
