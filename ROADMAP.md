# Roadmap — ANet Switcher

Краткий план развития. **Что уже есть в продукте** — в **[docs/manual.md](docs/manual.md)**, **`switcher.example.toml`** и кратком **[README.md](README.md)** (не дублируем здесь длинными списками).

| | |
|--|--|
| **Платформа** | Ubuntu Server, **systemd**, один процесс **uvicorn** (`--workers 1`) — см. **docs/manual.md**. |
| **Установка** | **`scripts/install-ubuntu.sh`** — см. **README** и **docs/manual.md**. |
| **ANet ≥0.7** | Сделано: `[[servers]]`/`dsn`, frag-handshake, автодописывание блоков, API `host:port`. |
| **События / failover** | Сделано: webhooks + **GET /events** (SQLite-персист + in-memory fallback); **`failover_policy`**; grace/streak (mismatch **и** joint ANet+egress fail) + retry egress перед RR; **align_egress**; **`switch_history`** (default 20) + **flap** в **GET /status**/UI. |
| **Метрики / обогащение** | Сделано: **`GET /status`**, **`/servers/status`**, **`/client/stats`**, **`/metrics/speed`** — без Unix IPC клиента. Пробы пула с underlay **по умолчанию** (`probe_via_iface` / lan / `eth0`; `off` — default route); ICMP через **icmplib** (без бинаря `ping`, нужен `CAP_NET_RAW`); egress-check через TUN + кэш DNS hostname при блипах. |
| **Docker / UI** | Сделано: fat-container на **bridge** (без host network; publish API/WG); remote **`server_runtime`** + migrate; **`scripts/migrate-host-to-docker.sh`**; кабинет **`/ui/`**. |
| **Rate limit / confirm** | Сделано: лимит POST по IP и по токену; отдельный лимит на опасные пути; опциональный **`api_dangerous_post_confirm`**. |
| **Бэкап** | Сделано: **`GET /backup`**, **`GET /backup/manifest`**, **`scripts/backup-switcher.sh`**. |
| **Аудит / configure** | Сделано: поле **actor** в audit; семантическая проверка server.toml; **`POST /servers/configure/rollback`**. |
| **Double VPN** | Сделано (v1): WG в **container netns** → NAT на ANet; peers / PSK / `.conf`+QR; LAN+public Endpoint (= адрес хоста + publish); **`POST /double-vpn/import`**; API + UI. LTE: **fwmark** → eth0 контейнера; опц. **`double_vpn_alt_ports`**; opt-in **`double_vpn_host_on_wan`** (split внутри netns). |

Failover и обогащение API опираются на **egress IP**, **ANet handshake**, **`/proc/net/dev`** / опциональный JSON (**`client_stats_*`**). Unix-socket IPC **anet-client** в план не входит: у upstream нет стабильного контракта, а текущий контур закрывает сценарии. Имеет смысл снова смотреть только если у ANet появится документированный IPC **и** обнаружится реальный gap.

**`api_auth`** — не пункт roadmap: достаточно включить в конфиге / env при выходе API за доверенный LAN (см. **SECURITY.md**).

---

## Качество (в работе)

| # | Тема | Кратко |
|---|------|--------|
| Q.1 | **Coverage** | Floor CI **~38%** / факт **~43%**. Дальше: mocked маршруты **`main`**, handshake/process в **`checker`**, поднять `--cov-fail-under` ступенями. |
| Q.2 | **SSH-моки** | Фикстуры вместо живого Paramiko: **`remote_ssh`**, **`server_bootstrap`**, **`server_configure`**, **`updates_apply`**, migrate — стабильные unit/API-тесты без нод. |

---

## Дальше (по желанию)

| # | Тема | Кратко |
|---|------|--------|
| D.1 | **Double VPN multi-iface** | Несколько WG-интерфейсов / профилей на одном хосте (сейчас один `wg0`-контур). |
| D.2 | **Double VPN провайдеры** | Абстракция провайдера за пределами WireGuard (другой outer tunnel), без ломки текущего API peers/`.conf`. |
| D.3 | **Обновление образа свитчера** | Выкат кода/образа fat-container через управляемый путь на хосте (`docker compose build` из **релизного** дерева). Готовые образы в registry **не** публикуются — пользователь собирает сам. **`POST /updates/apply`** обновляет только ANet-бинарники, не образ свитчера. |
| D.5 | **Split tunnel (оба слоя)** | Раздельная маршрутизация: часть префиксов (LAN, локальные/региональные сети, выбранные сервисы) — через underlay/WAN, остальной трафик — через double VPN. **Слой B** (bridge): профили/списки поверх уже существующего `exclude_route_for` + LAN MASQUERADE. **Слой A** (клиент): опциональный `AllowedIPs` в выдаваемых `.conf`/QR (глобально и per-peer). Согласовать DNS со схемой; UI-редактор списков — по желанию позже. |
| D.12 | **Устойчивый return-path WG (fwmark)** | У `wg0` mark может остаться, а **`ip rule` + table default via LAN** после аптайма/рестартов ANet пропасть: ответы пирам с публичных endpoint уходят в TUN вместо underlay → handshake с WAN/LTE не завершается (LAN-пиры при этом живы). Нужно: при start/autostart и периодически/после событий клиента **перепроверять и чинить** fwmark→LAN table; алерт в **GET /double-vpn/status**, если mark есть, а rule/table нет; в example/manual — `double_vpn_lan_iface` / fwmark. Дополняет host_on_wan. |

---

## Как вести файл

1. Реализовали пункт → описание в **docs/manual.md** / **`switcher.example.toml`** → строку из таблиц выше обновить.
2. Крупные эпики — отдельные **issues**; здесь одна строка-напоминание.
