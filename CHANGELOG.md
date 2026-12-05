# Changelog

Формат основан на [Keep a Changelog](https://keepachangelog.com/ru/1.1.0/).
Версия пакета — в **`pyproject.toml`** / **`anet_switcher.__version__`**.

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

## [Unreleased]

### Added

- Rate limit: лимит на опасные POST, ключ IP+actor; опциональный **`api_dangerous_post_confirm`**
- **`GET /backup`**, **`GET /backup/manifest`**, **`scripts/backup-switcher.sh`**
- Audit/events: поле **`actor`**; семантика server.toml при configure; **`POST /servers/configure/rollback`**
- Расширенный pytest suite (config/auth/db/stats/helpers); coverage floor CI **38%** (~40% сейчас)
- **Double VPN** (WireGuard v1): outer WG на хосте → NAT на ANet; **`/double-vpn/*`**, peers `.conf`/QR, UI, `wireguard-tools` в Docker
- Double VPN: PSK, dual-stack Address, **`POST /double-vpn/import`** из wg-quick conf (миграция без смены клиентских `.conf`)
- Double VPN: LAN + public Endpoint (`double_vpn_endpoint_public`, `?endpoint=lan|public`) в `.conf`/QR и UI
- Документация: README / manual / ROADMAP / SECURITY / example.toml / compose — Double VPN (LAN+public, import)

### Fixed

- Поиск `switcher.toml` снова учитывает корень репозитория после переезда в `anet_switcher/`
- UI (`web/dist`) включается в wheel; entrypoint `__main__` использует объект `app`
- Pre-commit Ruff pin совпадает с `uv.lock`; mypy без ignore на bootstrap/configure/apply
- Адаптер `progress_sink` для фонового `/updates/apply` (раньше kwargs вызывались как positional dict)

### Changed

- ROADMAP: deb-пакет снят с планов; пункты 2.1 / 3.1 / §6 отмечены сделанными
- ROADMAP: Unix IPC **anet-client** снят с планов — failover/обогащение уже через egress, handshake, `/proc`/JSON
- ROADMAP: Done-строки (align_egress, migrate); **`api_auth`** = ops; секция «Дальше» D.1–D.3 (DVPN multi-iface/провайдеры, образ свитчера)
- **`egress_first` / `switcher_full`**: при mismatch, если фактический egress ∈ `servers`, sync endpoint на него (без blind round-robin; soft без restart при живом ANet)
- Double VPN: MASQUERADE/FORWARD WG→LAN (`eth0`) — иначе `exclude_route_for` ломает клиентов за WG (HA/Sber и т.п.)
- Double VPN: default **`DNS = 1.1.1.1,8.8.8.8`** в клиентских `.conf`, если `double_vpn_dns` пуст (иначе mobile «connected» без резолва)
- Double VPN: клиентские `.conf` — **MTU 1280**, **AllowedIPs = 0.0.0.0/0** (IPv4-only) для стабильного mobile
- Double VPN: **fwmark** + LAN routing table для ответов пирам (LTE handshake не уходит в ANet TUN); **`double_vpn_fwmark`**
- Double VPN: опц. **`double_vpn_alt_ports`** (UDP REDIRECT, default 443→listen) для операторов, режущих нестандартный порт
- Docs/ROADMAP: Double VPN mobile/LTE (fwmark, alt ports, LAN MASQUERADE) отражены в manual / README / SECURITY / example.toml
