# Roadmap — ANet Switcher

Краткий план развития. **Что уже есть в продукте** — в **[docs/manual.md](docs/manual.md)**, **`switcher.example.toml`** и кратком **[README.md](README.md)** (не дублируем здесь длинными списками).

| | |
|--|--|
| **Платформа** | Ubuntu Server, **systemd**, один процесс **uvicorn** (`--workers 1`) — см. **docs/manual.md**. |
| **Установка** | **`scripts/install-ubuntu.sh`** — см. **README** и **docs/manual.md**. |
| **ANet ≥0.7** | Сделано: `[[servers]]`/`dsn`, frag-handshake, автодописывание блоков, API `host:port`. |
| **События / failover** | Сделано: webhooks + **GET /events** (SQLite-персист + in-memory fallback); **`failover_policy`**; grace/streak (mismatch **и** joint ANet+egress fail) + retry egress перед RR; **align_egress**; **`switch_history`** (default 20) + **flap** в **GET /status**/UI. |
| **Метрики / обогащение** | Сделано: **`GET /status`**, **`/servers/status`**, **`/client/stats`**, **`/metrics/speed`** — без Unix IPC клиента. Пробы пула с underlay **по умолчанию** (`probe_via_iface` / lan / `eth0`; `off` — default route); ICMP через **icmplib** (без бинаря `ping`, нужен `CAP_NET_RAW`); egress-check через TUN + кэш DNS hostname при блипах. |
| **Docker / UI** | Сделано: fat-container на **bridge** (без host network; publish API/WG); LAN return-path через underlay (`docker_lan_routes`: узкий `/24` из `double_vpn_endpoint` или `docker_lan_cidrs`, heal после ANet `/1` + delayed startup); update **`scripts/update-docker-switcher.sh`** (sync listen↔`.env`, `ports: !override`, LAN health без hairpin-fail); remote **`server_runtime`** + migrate; **`scripts/migrate-host-to-docker.sh`**; кабинет **`/ui/`**. |
| **Ops hardening** | Сделано (O.1–O.7): ICMP soft/`filtered` + `reachable` без ICMP; **apply-client** merge LAN `exclude_route_for`; fwmark heal в `restart_anet_client`; `host_on_wan` `needs_reapply` для пустой table/`from`; compose listen sync / alt-port WARN. |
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
| O.8 | **check-loop probe_via_iface** | Failover в **`main`** зовёт **`check_anet_reachable`** без **`via_iface`**, а **`/servers/status`** — с underlay (`resolve_probe_via_iface`). На Docker bridge без **`host_on_wan`** handshake может уходить в TUN → ложный **`anet_ok`** / spurious restart-failover. Прокинуть тот же underlay (или явная политика: active via TUN, pool via underlay). |
| O.9 | **suggested_lan vs docker_lan_cidrs** | **`suggested_lan_exclude_prefixes`** всегда предпочитает endpoint `/24` и игнорирует явный **`docker_lan_cidrs`**. Apply-client merge может разъехаться с маршрутами, которые реально ставит **`docker_lan_cidrs()`**. Align: явный cidrs → тот же список в excludes. |
| O.10 | **heal log vs ok=false** | **`_heal_double_vpn_routing`** / callers считают «repaired» по **`reapplied=True`**, хотя **`maybe_reapply_*`** ставят флаг и при **`ok=False`**. Логировать success только при **`ok`**, иначе warning с error. |
| O.11 | **RFC1918 fallback docker_lan** | Пустой **`docker_lan_cidrs`** + non-private endpoint снова тащит весь RFC1918 (`10/8`, `172.16/12`, `192.168/16`) в underlay — частные префиксы, которые должны идти в ANet, уходят мимо. Уже сужать (warn / require cidrs / только docker on-link). |
| O.12 | **reachable в exception-path** | В **`collect_servers_status`** при исключении в пробе у ноды нет **`reachable`** (и icmp) — ломает контракт O.1. Всегда выставлять **`reachable = anet \|\| ssh`**. |
| O.13 | **_route_line_ok gateway substring** | Проверка **`via {gw}`** через substring: `172.18.0.1` матчит `172.18.0.10` → ложный healthy. Сравнивать токены/`via` next-hop целиком. |
| Q.3 | **Coverage глубже** | Ещё mocked маршруты / check-loop в **`main`**; `run_bootstrap` e2e; **`ssh_password_auth`** / **`bandwidth_ssh`**; поднимать floor ступенями при стабильном запасе. |

---

## Как вести файл

1. Реализовали пункт → описание в **docs/manual.md** / **`switcher.example.toml`** → строку из таблиц выше обновить.
2. Крупные эпики — отдельные **issues**; здесь одна строка-напоминание.
