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

### Security

- Документирован LAN vs auth; opt-in **`api_trust_x_forwarded_for`**
- XSS escape в UI; audit без `rendered_preview`; webhook metadata blocklist

## [Unreleased]

### Planned

- См. **[ROADMAP.md](ROADMAP.md)**
