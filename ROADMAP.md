# Roadmap — ANet Switcher

Краткий план развития. **Что уже есть в продукте** — в **[docs/manual.md](docs/manual.md)**, **`switcher.example.toml`** и кратком **[README.md](README.md)** (не дублируем здесь длинными списками).

| | |
|--|--|
| **Платформа** | Ubuntu Server, **systemd**, один процесс **uvicorn** (`--workers 1`) — см. **docs/manual.md**. |
| **Установка** | **`scripts/install-ubuntu.sh`** — см. **README** и **docs/manual.md**. |
| **ANet ≥0.7** | Сделано: `[[servers]]`/`dsn`, frag-handshake, автодописывание блоков, API `host:port`. |
| **События / failover** | Сделано: webhooks + кольцо + **GET /events**; **`failover_policy`** (egress + handshake). |
| **Метрики / обогащение** | Сделано: **`GET /status`**, **`/servers/status`**, **`/client/stats`**, **`/metrics/speed`** — без Unix IPC клиента. |
| **Docker / UI** | Сделано: fat-container; remote **`server_runtime`** + migrate; кабинет **`/ui/`**. |
| **Rate limit / confirm** | Сделано: лимит POST по IP и по токену; отдельный лимит на опасные пути; опциональный **`api_dangerous_post_confirm`**. |
| **Бэкап** | Сделано: **`GET /backup`**, **`GET /backup/manifest`**, **`scripts/backup-switcher.sh`**. |
| **Аудит / configure** | Сделано: поле **actor** в audit; семантическая проверка server.toml; **`POST /servers/configure/rollback`**. |
| **Double VPN** | Сделано (v1): WireGuard на хосте свитчера → NAT на ANet; peers CRUD / `.conf` / QR; API **`/double-vpn/*`** + UI. Later: multi-iface, другие провайдеры (`providers/`). |

Failover и обогащение API опираются на **egress IP**, **ANet handshake**, **`/proc/net/dev`** / опциональный JSON (**`client_stats_*`**). Unix-socket IPC **anet-client** в план не входит: у upstream нет стабильного контракта, а текущий контур закрывает сценарии. Имеет смысл снова смотреть только если у ANet появится документированный IPC **и** обнаружится реальный gap.

---

## Качество (в работе)

| # | Тема | Кратко |
|---|------|--------|
| Q.1 | **Coverage** | Сейчас floor CI **~38%** / факт **~40%**. Дальше: mocked маршруты **`main`**, handshake/process в **`checker`**, поднять `--cov-fail-under` ступенями. |
| Q.2 | **SSH-моки** | Фикстуры вместо живого Paramiko: **`remote_ssh`**, **`server_bootstrap`**, **`server_configure`**, **`updates_apply`**, migrate — стабильные unit/API-тесты без нод. |

---

## Как вести файл

1. Реализовали пункт → описание в **docs/manual.md** / **`switcher.example.toml`** → строку из таблиц выше обновить.
2. Крупные эпики — отдельные **issues**; здесь одна строка-напоминание.
