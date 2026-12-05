# Bootstrap и конфигурация ANet-серверов

Подробный сценарий первичной установки **anet-server** на ноды и работа с шаблонами. Базовый чеклист «поднять свитчер» — в корневом **[README.md](../README.md)**.

Общая справка по HTTP API, всем ключам TOML и переменным окружения — **[manual.md](manual.md)**. Схемы конфигов upstream — [anet-server `config.rs`](https://github.com/ZeroTworu/anet/blob/master/anet-server/src/config.rs), пример **`../examples/server.toml.minimal`**.

---

## Два пайплайна конфигурации

### 1. С нуля (инфраструктуры ещё нет)

Ориентир — [документация ANet](https://github.com/ZeroTworu/anet/blob/master/contrib/docs/anet.ru.md) и **`contrib/config`** в upstream.

**POST /servers/bootstrap** с пустым **`anet_server_bootstrap_server_toml_template`**: TLS и ключи генерируются **на машине свитчера** (`bootstrap_local_tls.py`, `anet_ed25519_keygen.py`); готовый **`server.toml`** сохраняется в **SQLite** (`anet_server_config_db`, по умолчанию рядом с **`state_persistence_path`**) и заливается на ноду той же логикой, что **POST /servers/configure** (источник правды — БД). Если путь к БД не задан, **`server.toml`** уходит по SFTP как при ручной заливке.

**`write_client_toml`**: файл на свитчере и при наличии БД — запись в **`client_templates`**. Имена шаблонов в БД: **`bootstrap_server_template_name`** / **`bootstrap_client_template_name`** (только один хост в запросе) или автоматически **`bootstrap-server-{хост}`** / **`bootstrap-client-{хост}`**.

Свой файл шаблона без **`{quic_cert_pem}`** — прежняя схема путей к сертификатам на ноде. См. **`examples/server.toml.minimal`**.

Дальше обычно — **POST /updates/apply**, round-robin.

### 2. Уже есть ноды

Включите **`anet_server_configure_enabled`** и путь к БД **`anet_server_config_db`**.

- **POST /servers/config/import/server** — по SSH прочитать **`server.toml`** с хоста из **`servers`** и сохранить запись в **`server_templates`**.
- **POST /servers/config/import/client** — прочитать локальный **`client.toml`** (по умолчанию **`client_toml_path`**) и сохранить в **`client_templates`**. Для ANet ≥0.7 в шаблоне желателен **`[[servers]]`**; без него apply на диск всё равно допишет блоки из **`servers`** (см. **manual.md** → «ANet ≥0.7»).

Дальше правки шаблонов в SQLite, **POST /servers/config/bindings** и **POST /servers/configure**. Файл SQLite содержит секреты — ограничьте права на диске.

---

## Флаги и ключи конфигурации (bootstrap / configure)

Нужны **`remote_management_enabled`** и **`anet_server_bootstrap_enabled`** для **POST /servers/bootstrap**. Слот тот же, что у **POST /updates/apply** (не параллелить).

| Ключ / флаг | Назначение |
|-------------|------------|
| **anet_server_bootstrap_host_allowlist** | **Пустой список** — в теле bootstrap разрешён любой SSH-хост (удобно для новой ноды, риск при открытом API). **Непустой** — только перечисленные хосты или хосты из **`servers`**. |
| **anet_server_bootstrap_server_toml_template** | Путь к шаблону **`server.toml`** в формате upstream. **Пусто** — встроенный шаблон с секциями **`[network]`**, **`[server]`**, **`[crypto]`**, **`[authentication]`**, **`[stealth]`**. |
| **anet_server_bootstrap_unit_template** | Путь к unit systemd; те же плейсхолдеры. **Пусто** — встроенный минимальный unit (**`Type=simple`**, **`ExecStart={install_dir}/{binary_name}`**). |
| **anet_server_bootstrap_server_toml_name** | Имя файла в **`anet_server_install_dir`**, по умолчанию **`server.toml`**. |
| **anet_bootstrap_credentials_enabled** | Для **POST /servers/bootstrap/stack** (пароль SSH в JSON). Только с HTTPS / приватной сетью и **`ANET_BOOTSTRAP_CREDENTIALS`**. |
| **anet_server_configure_enabled** | CRUD **`/servers/config/*`** и **POST /servers/configure**; без **`true`** — **403**. |

---

## Плейсхолдеры шаблона `server.toml`

Подстановки при рендере (bootstrap / configure):

**`{ssh_host}`**, **`{install_dir}`**, **`{binary_name}`**, **`{service_name}`**, **`{server_toml_remote_path}`**; **`{anet_listen}`** и **`{quic_bind_to}`** (UDP/QUIC bind, по умолчанию **`0.0.0.0:8443`**); **`{ssh_bind_to}`**, **`{vnc_bind_to}`**, **`{ssh_host_key}`**; сеть **`{network_mask}`**, **`{network_net}`**, **`{network_gateway}`**, **`{network_self_ip}`**, **`{network_if_name}`**, **`{network_mtu}`**; крипто-пути **`{quic_cert}`**, **`{quic_key}`**, **`{server_signing_key}`**; **`{auth_server_token}`**.

---

## HTTP: bootstrap и stack (кратко)

Полный перечень полей ответов и кодов — в **[manual.md](manual.md)** (раздел **API**) и в интерактивной документации **GET /docs** на запущенном сервисе.

- **POST /servers/bootstrap** — zip с GitHub, каталог на ноде, бинарник, **`anet.tag`**, **`server.toml`**, unit. Тело: **`host`** / **`hosts`**; **`version`**; **`anet_listen`**; **`if_present`**; **`dry_run`**; **`write_client_toml`**, **`client_address`**; **`bootstrap_server_template_name`**, **`bootstrap_client_template_name`** (один хост). **409**, если занят слот apply.
- **POST /servers/bootstrap/stack** — при необходимости клиент на свитчере с релиза, pubkey по паролю на ноду, запись **`servers`** в **`switcher.toml`**, затем тот же bootstrap. Поля **`ssh_host`**, **`ssh_password`**, **`anet_listen`**, **`servers_entry`**, флаги **`install_local_client`**, **`append_servers_entry`**, **`dry_run`** и др. См. OpenAPI.

---

## Безопасность (bootstrap)

- **POST /servers/bootstrap** пишет на ноды по SSH — **allowlist**, **`api_auth`**, не публикуйте API в интернет без reverse proxy.
- **POST /servers/bootstrap/stack** передаёт пароль в JSON — только **HTTPS** / приватная сеть; не логируйте тело на прокси.
- **POST /servers/configure** меняет **`server.toml`** на нодах по данным SQLite — включайте **`anet_server_configure_enabled`** только когда нужно; не коммитьте секреты в шаблоны в git.
