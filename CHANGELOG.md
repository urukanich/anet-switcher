# Changelog

Формат основан на [Keep a Changelog](https://keepachangelog.com/ru/1.1.0/).
Версия пакета — в **`pyproject.toml`** / **`anet_switcher.__version__`**.

## [Unreleased]

## [0.10.1] — 2026-12-12

### Fixed

- Docker bridge: LAN return-path (`docker_lan_routes`) — узкий `/24` из private `double_vpn_endpoint` (иначе RFC1918 / `docker_lan_cidrs`) через underlay gateway; иначе после ANet `/1` ответы published API/UI уходят в TUN. Heal на старте (delayed 2/8/20s), в check-loop и после restart anet-client. **GET /status** → `docker_lan_routing`
- Compose publish WG: host и container port оба из `ANET_DOUBLE_VPN_PORT` (раньше container всегда 51820)
- **O.3**: `restart_anet_client` reapply fwmark→LAN (`maybe_reapply_wg_endpoint_routing`), не только docker_lan / host_on_wan
- **O.4**: `host_on_wan_status.needs_reapply` при пустой ANet-table / missing `from <subnet>`
- **O.2**: **`POST /servers/config/apply-client`** merge LAN `exclude_route_for` (старый client.toml + `/24` из endpoint); валидация шаблона — синтаксис TOML, не семантика server.toml
- **O.1**: ICMP без ответа → `ok: null` + `soft`/`filtered` (не hard-fail); у ноды **`reachable`** только по ANet/SSH
- **O.5/O.7**: update-скрипт sync `ANET_DOUBLE_VPN_PORT` из TOML, авто `ports: !override`, WARN без publish alt UDP; LAN `/health` по private `hostname -I` (hairpin → WARN, не exit 1)

### Added

- **`scripts/update-docker-switcher.sh`**: checkout релизного тега, compose build/up, проверка localhost и LAN `/health`
- Миграция Docker пишет `.env` + `ports: !override`, чтобы не склеивать лишний publish 51820
- Документация: Docker bridge и **`client.toml`** — LAN в **`exclude_route_for`**; apply-client сохраняет LAN excludes

## [0.10.0] — 2026-12-12

### Added

- **`probe_via_iface`** / **`ANET_PROBE_VIA_IFACE`**: пробы пула с underlay **по умолчанию** (`double_vpn_lan_iface` / `eth0`; `off` — default route); egress-check по-прежнему через TUN (`egress_via_iface`)
- ICMP в **`/servers/status`** / **`observability`**: **icmplib** вместо системного `ping` (нужен `CAP_NET_RAW`; без `iputils-ping` в образе)
- Персист событий в SQLite (`event_persist_path` / `event_persist_max`); **GET /events** читает с диска (`persisted`, фильтр `kind`)
- **GET /status**: `flap` / `flap_count` / `last_flap_at` (быстрый A→B→A в `switch_history`); UI dashboard показывает flap
- Double VPN **`double_vpn_host_on_wan`**: хост → underlay, гости WG → ANet table; status `host_on_wan*`
- Double VPN **D.12**: устойчивый return-path fwmark→LAN — `wg_endpoint_routing_status` / heal в check-loop и после restart anet-client; **GET /double-vpn/status** → `endpoint_routing_ok` / `endpoint_routing_alert` (mark без rule/table)
- Тесты Q.1: mocked handshake/process/`systemctl` в **`checker`**; API-маршруты stats/backup/updates/switch/DVPN/config
- Тесты Q.2: **`FakeRemote`** + SSH/SFTP mocks для **`remote_ssh`**, configure, bootstrap, updates_apply; CI **`--cov-fail-under=52`**

### Changed

- **Breaking (Docker):** fat-container на **bridge** без **`network_mode: host`**; publish TCP 8765 + WG UDP; TUN/wg0 только в контейнере (маршруты хоста не трогаем). Endpoint `.conf` = IP/DNS хоста + published port
- Default **`state_switch_history_max` = 20** (было 0); `0` по-прежнему выключает history
- Egress-check: кэш DNS (~1 ч) + HTTP на IP с Host/SNI; при `egress_via_iface` — bind к TUN (host_on_wan)
- Failover: streak/grace и один retry egress перед switch при совместном fail handshake+egress (меньше ложных RR→`align_egress`); явный mismatch при живом туннеле без замедления сверх прежнего confirm

## [0.9.0] — 2026-12-05

### Added

- Rate limit: лимит на опасные POST, ключ IP+actor; опциональный **`api_dangerous_post_confirm`**
- **`GET /backup`**, **`GET /backup/manifest`**, **`scripts/backup-switcher.sh`**
- Audit/events: поле **`actor`**; семантика server.toml при configure; **`POST /servers/configure/rollback`**
- Расширенный pytest suite (config/auth/db/stats/helpers); coverage floor CI **38%** (~44% сейчас)
- **Double VPN** (WireGuard v1): outer WG на хосте → NAT на ANet; **`/double-vpn/*`**, peers `.conf`/QR, UI, `wireguard-tools` в Docker
- Double VPN: PSK, dual-stack Address, **`POST /double-vpn/import`** из wg-quick conf (миграция без смены клиентских `.conf`)
- Double VPN: LAN + public Endpoint (`double_vpn_endpoint_public`, `?endpoint=lan|public`) в `.conf`/QR и UI
- Double VPN: **`double_vpn_fwmark`**, **`double_vpn_lan_iface`**, **`double_vpn_alt_ports`** (UDP REDIRECT, default 443→listen)
- Документация: README / manual / ROADMAP / SECURITY / example.toml — Double VPN (LAN+public, mobile/LTE, import)

### Fixed

- Поиск `switcher.toml` снова учитывает корень репозитория после переезда в `anet_switcher/`
- UI (`web/dist`) включается в wheel; entrypoint `__main__` использует объект `app`
- Pre-commit Ruff pin совпадает с `uv.lock`; mypy без ignore на bootstrap/configure/apply
- Адаптер `progress_sink` для фонового `/updates/apply` (раньше kwargs вызывались как positional dict)
- Double VPN: ответы WG пирам через LAN fwmark (LTE handshake не уходит в ANet TUN)
- Double VPN: MASQUERADE/FORWARD WG→LAN — иначе `exclude_route_for` ломает клиентов за WG
- Double VPN: default DNS / MTU 1280 / IPv4-only AllowedIPs в клиентских `.conf`

### Changed

- ROADMAP: deb-пакет и Unix IPC anet-client сняты с планов; Done-строки (align_egress, migrate, Double VPN mobile)
- **`egress_first` / `switcher_full`**: sync endpoint на фактический egress ∈ `servers` (soft без restart при живом ANet)

## [0.8.0] — 2026-12-05

### Added

- События: in-memory ring, webhooks, **`GET /events`**
- **`failover_policy`**: `egress_first` | `switcher_full` | `client_native`
- Docker fat-container (switcher + client), remote **`server_runtime`**, **`POST /servers/migrate-to-docker`**
- Веб-кабинет **`/ui/`**
- Pytest suite; **uv** / **Ruff** / **pyproject.toml** / CI
- Пакет **`anet_switcher`**, pre-commit, coverage, mypy (мягкий)

### Changed

- ANet ≥0.7: `[[servers]]` / `dsn`, frag-handshake, автодописывание блоков
- Локальный lifecycle клиента: **`client_runtime`** `systemd` | `process`
- Egress: **`egress_via_iface`** (default `anet-client`) — не принимать домашний WAN как ok; process-runtime reap orphan/zombie
- Remote anet-server compose: cwd + `NET_ADMIN`/`/dev/net/tun` (без `--config`)
- **`POST /servers/migrate-to-docker`**: probe **`docker compose`**; opt-in **`install_docker`** (Ubuntu/Debian)

### Security

- Документирован LAN vs auth; opt-in **`api_trust_x_forwarded_for`**
- XSS escape в UI; audit без `rendered_preview`; webhook metadata blocklist
