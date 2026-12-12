# Roadmap — ANet Switcher

Краткий план развития. **Что уже есть в продукте** — в **[docs/manual.md](docs/manual.md)**, **`switcher.example.toml`** и кратком **[README.md](README.md)** (не дублируем здесь длинными списками).

| | |
|--|--|
| **Платформа** | Ubuntu Server, **systemd**, один процесс **uvicorn** (`--workers 1`) — см. **docs/manual.md**. |
| **Установка** | **`scripts/install-ubuntu.sh`** — см. **README** и **docs/manual.md**. |
| **ANet ≥0.7** | Сделано: `[[servers]]`/`dsn`, frag-handshake, автодописывание блоков, API `host:port`. |
| **События / failover** | Сделано: webhooks + кольцо + **GET /events**; **`failover_policy`**; grace/streak; **align_egress** (sync на фактический egress ∈ `servers`, soft без restart). |
| **Метрики / обогащение** | Сделано: **`GET /status`**, **`/servers/status`**, **`/client/stats`**, **`/metrics/speed`** — без Unix IPC клиента. |
| **Docker / UI** | Сделано: fat-container; remote **`server_runtime`** + migrate (+ compose probe / **`install_docker`**); host **`scripts/migrate-host-to-docker.sh`**; кабинет **`/ui/`**. |
| **Rate limit / confirm** | Сделано: лимит POST по IP и по токену; отдельный лимит на опасные пути; опциональный **`api_dangerous_post_confirm`**. |
| **Бэкап** | Сделано: **`GET /backup`**, **`GET /backup/manifest`**, **`scripts/backup-switcher.sh`**. |
| **Аудит / configure** | Сделано: поле **actor** в audit; семантическая проверка server.toml; **`POST /servers/configure/rollback`**. |
| **Double VPN** | Сделано (v1): WG → NAT на ANet (+ MASQUERADE на LAN при `exclude_route_for`); peers / PSK / `.conf`+QR; LAN+public Endpoint; **`POST /double-vpn/import`**; API + UI. Мобильные: DNS/MTU/IPv4 AllowedIPs; **fwmark** ответов WG через LAN (LTE); опц. **`double_vpn_alt_ports`** (UDP 443→listen). |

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
| D.4 | **Мониторинг пула с underlay** | Сейчас handshake/SSH/ICMP до **активного** сервера идут с LAN/WAN (`exclude_route` → eth0), а до **остальных** из `servers` — через `anet-client`. Нужно проверять **весь** пул с реального underlay (провайдер/eth0), как при будущем switch: bind/fwmark/policy routing или временный exclude на probe. Egress-check по-прежнему через TUN (`egress_via_iface`). |
| D.5 | **Split tunnel (оба слоя)** | Раздельная маршрутизация: часть префиксов (LAN, локальные/региональные сети, выбранные сервисы) — через underlay/WAN, остальной трафик — через double VPN. **Слой B** (bridge): профили/списки поверх уже существующего `exclude_route_for` + LAN MASQUERADE. **Слой A** (клиент): опциональный `AllowedIPs` в выдаваемых `.conf`/QR (глобально и per-peer). Согласовать DNS со схемой; UI-редактор списков — по желанию позже. |
| D.6 | **ICMP через icmplib** | Сейчас `include_icmp` зовёт системный `ping` (`observability.icmp_ping_probe`); в fat-container бинаря нет → `ok: null`. Перейти на **icmplib** (raw socket), без `iputils-ping` в образе. Нужен `CAP_NET_RAW` (уже в compose). Контракт поля `icmp` в `/servers/status` и `/servers/observability` сохранить. |
| D.7 | **Меньше ложных failover** | По событиям: краткие блипы (ANet timeout + DNS/`Errno -3` на egress, реже egress via eth0) → RR switch, через ~3–4 мин soft `align_egress` назад. Ужесточить подтверждение перед сменой endpoint: streak/grace не только при живом ANet+mismatch, но и при совместном fail handshake+egress; опциональный повтор egress-check перед switch. Цель — меньше «убежал→вернулся», без замедления реакции на реальный обрыв. |
| D.8 | **Персист событий** | **GET /events** — только in-memory кольцо (`event_history_max`); после рестарта и за горизонтом кольца история теряется (lifetime `switches_count` остаётся). Нужны запись на диск / ротация / экспорт (файл или SQLite рядом со state), чтобы разбирать failover за недели. |
| D.9 | **Egress-check без ложного DNS** | Блипы часто дают `Temporary failure in name resolution` на `egress_check_url` вместе с ANet timeout. Сделать проверку устойчивее к DNS: URL по IP, кэш резолва, или отдельный путь резолва не через «ломающийся» stub — чтобы глитч резолвера не выглядел как мёртвый VPN (дополняет D.7). |
| D.10 | **Наблюдаемость switch/flap** | Включить и задокументировать **`state_switch_history_max`** для непустого **`switch_history`** в **GET /status**; опционально — признак/счётчик flap (быстрый «убежал→align назад») в status/UI/events поверх D.7–D.8. |
| D.11 | **Хост на WAN, гости в ANet** | Сейчас fat-container с **`network_mode: host`** + full-tunnel `anet-client` меняет egress **всей машины**, не только WG-гостей. Разделить: обычный трафик хоста → underlay/eth0 (IP провайдера); Double VPN (WG→TUN) и проверки свитчера (`egress_via_iface`) → ANet. Предпочтительно **policy routing** при сохранении host network (не просто убрать `network_mode: host`). Не сломать fwmark/LTE, MASQUERADE, `exclude_route_for`. |
| D.12 | **Устойчивый return-path WG (fwmark)** | У `wg0` mark может остаться, а **`ip rule` + table default via LAN** после аптайма/рестартов ANet пропасть: ответы пирам с публичных endpoint уходят в TUN вместо underlay → handshake с WAN/LTE не завершается (LAN-пиры при этом живы). Нужно: при start/autostart и периодически/после событий клиента **перепроверять и чинить** fwmark→LAN table; алерт в **GET /double-vpn/status**, если mark есть, а rule/table нет; в example/manual — `double_vpn_lan_iface` / fwmark. Связано с D.11, но чинится отдельно и раньше. |

---

## Как вести файл

1. Реализовали пункт → описание в **docs/manual.md** / **`switcher.example.toml`** → строку из таблиц выше обновить.
2. Крупные эпики — отдельные **issues**; здесь одна строка-напоминание.
