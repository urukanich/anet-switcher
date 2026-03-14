# ANet Switcher

Сервис на **Python + FastAPI**, который при обрыве VPN переключает клиент **anet-client** на следующий сервер по схеме **round-robin**.

## Основания для переподключения

1. **Недоступность VPN** — handshake ANet (Phase I → Phase II) до текущего сервера не проходит.
2. **Трафик не через VPN** — текущий внешний IP машины не совпадает с IP выбранного ANet-сервера (значит трафик идёт мимо туннеля).

При выполнении любого из условий свитчер подменяет `address` в `client.toml` на следующий в списке сервер и перезапускает `anet-client` через `systemctl restart anet-client`.

## Требования

- Python 3.10+
- Запущенный и настроенный **anet-client** (systemd unit `anet-client.service`)
- Один общий **client.toml** с ключами; все серверы в списке должны быть доступны с теми же ключами (один `server_pub_key` на пул серверов или одинаковые ключи на всех)

## Установка

На современных Debian/Ubuntu (PEP 668) пакеты нельзя ставить в системный Python через `pip install` — используйте **виртуальное окружение**:

```bash
cd ~/anet-switcher   # или /opt/anet-switcher
python3 -m venv venv
source venv/bin/activate
pip install -r requirements.txt
```

Без `sudo`: установка идёт в каталог `venv/` внутри проекта.

## Конфигурация

Создайте конфиг (например, рядом с клиентом):

```bash
sudo cp /opt/anet-switcher/switcher.example.toml /opt/anet-client/switcher.toml
sudo nano /opt/anet-client/switcher.toml
```

Задайте:

- **client_toml_path** — путь к `client.toml` (в нём будет меняться только `[main]` → `address`).
- **anet_service_name** — имя systemd-сервиса, по умолчанию `anet-client`.
- **servers** — список `host:port` в порядке round-robin.
- **check_interval_sec** — интервал проверки (секунды), не меньше 15.
- **egress_check_url** — URL, возвращающий только внешний IP (например `https://api.ipify.org`).

Переменные окружения (опционально):

- `ANET_SWITCHER_CONFIG` — путь к TOML-конфигу.
- `ANET_CLIENT_TOML` — путь к client.toml.
- `ANET_SERVICE_NAME` — имя сервиса anet-client.
- `ANET_SWITCHER_INTERVAL` — интервал проверки (сек).
- `ANET_EGRESS_URL` — URL для проверки egress IP.
- `ANET_SWITCHER_API_HOST` / `ANET_SWITCHER_API_PORT` — хост/порт API (по умолчанию 127.0.0.1:8765).

## Запуск под systemd

В unit должен вызываться **Python из venv** (не системный `/usr/bin/python3`), иначе не найдутся установленные пакеты.

```bash
sudo cp anet-switcher.service /etc/systemd/system/
# Обязательно поправьте пути под свой каталог (ниже — если проект в /home/user/anet-switcher)
sudo nano /etc/systemd/system/anet-switcher.service
```

В unit задайте:
- **WorkingDirectory** — каталог с `main.py` (например `/home/user/anet-switcher` или `/opt/anet-switcher`).
- **ExecStart** — интерпретатор из venv: `…/anet-switcher/venv/bin/python -m uvicorn main:app --host 127.0.0.1 --port 8765`.
- **Environment=ANET_SWITCHER_CONFIG** — путь к `switcher.toml`.

Пример для установки в домашний каталог:

```ini
WorkingDirectory=/home/user/anet-switcher
Environment=ANET_SWITCHER_CONFIG=/home/user/anet-client/switcher.toml
ExecStart=/home/user/anet-switcher/venv/bin/python -m uvicorn main:app --host 127.0.0.1 --port 8765
```

Далее:

```bash
sudo systemctl daemon-reload
sudo systemctl enable anet-switcher
sudo systemctl start anet-switcher
```

Свитчер должен запускаться **после** `anet-client` (в unit указано `After=anet-client.service`). Для перезапуска anet-client сервис должен иметь права на `systemctl restart anet-client` (в примере unit — запуск от root).

## API

- **GET /** — кратко о сервисе.
- **GET /health** — для проверки живости (healthcheck).
- **GET /status** — текущее состояние свитчера: `current_server`, `egress_ip`, `server_ip`, `anet_ok`, `egress_ok`, `last_check_at`, `last_switch_at`, `switches_count`, `last_error`.
- **GET /servers/status** — статус всех серверов из конфига: для каждого — проверка ANet (handshake) и SSH (баннер), время в мс. Аналог скрипта check_servers.py.
- **POST /switch** — принудительно переключить на следующий сервер по round-robin и перезапустить anet-client.
- **GET /docs** — Swagger UI.

По умолчанию API слушает `127.0.0.1:8765` (только localhost).

## Поведение

- В фоне раз в `check_interval_sec` секунд:
  1. Читается текущий `address` из `client.toml`.
  2. Проверяется ANet handshake до этого адреса (по ключам из того же toml).
  3. Запрашивается текущий внешний IP по `egress_check_url` и сравнивается с IP текущего сервера (резолв хоста).
- Если **ANet недоступен** или **egress IP ≠ IP сервера** — берётся следующий в списке `servers` (round-robin), в `client.toml` подменяется `address`, выполняется `systemctl restart anet-client`.
- Если в списке только один сервер, переключение не выполняется (некуда переключать).

## Особенности реализации

- **Round-robin при одном сервере**: если в `servers` только один адрес, переключение не выполняется (следующий в списке совпадает с текущим).
- **Состояние при рестарте**: счётчик переключений `switches_count` и время `last_switch_at` хранятся только в памяти; при перезапуске процесса свитчера обнуляются.

## Roadmap

Подробный план развития, текущие ограничения и новые возможности — в [ROADMAP.md](ROADMAP.md).

## Безопасность

- Не держите API свитчера открытым в интернет: в unit по умолчанию `--host 127.0.0.1`.
- Конфиг и client.toml содержат чувствительные данные — права доступа только у root/нужного пользователя.
- Для перезапуска anet-client сервис запускается от root; при необходимости можно вынести вызов `systemctl` в отдельный helper с правами (sudoers).
