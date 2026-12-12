# Contributing

## Setup

Нужны **Python ≥ 3.10** и **[uv](https://docs.astral.sh/uv/)**.

```bash
git clone https://github.com/urukanich/anet-switcher.git
cd anet-switcher
uv sync --group dev
pre-commit install
```

Без uv: `python3 -m venv .venv && .venv/bin/pip install -r requirements.txt -r requirements-dev.txt`.

## Checks (как в CI)

```bash
uv run ruff check .
uv run ruff format .
uv run pytest
uv run mypy
```

CI: `.github/workflows/ci.yml` (Python 3.10 / 3.12).

## Layout

- Пакет приложения: **`anet_switcher/`**
- Совместимый entrypoint: корневой **`main.py`** → `uvicorn main:app` (systemd / Docker без смены команды)
- Альтернатива: `uv run anet-switcher` или `python -m anet_switcher`
- UI: **`web/dist`** в source tree; в wheel копируется в **`anet_switcher/web/dist`**
- Тесты: **`tests/`**; coverage floor в CI сейчас **52%** (~54% факт). SSH без нод: **`tests/ssh_fakes.py`** (`FakeRemote`)
- `switcher.toml` ищется: `ANET_SWITCHER_CONFIG` → cwd → корень репо → пакет → `/opt/anet-client/`

## Зависимости

Источник правды — **`pyproject.toml`** + **`uv.lock`**. Для pip/install-скрипта:

```bash
uv export --no-dev --no-hashes --no-emit-project -o requirements.txt
uv export --only-group dev --no-hashes --no-emit-project -o requirements-dev.txt
```

## PR

1. Ветка от `main`, осмысленные коммиты.
2. `pre-commit` / ruff / pytest зелёные.
3. Не коммитить `switcher.toml`, `client.toml`, ключи, `.env`, локальный `data/`.
4. Поведение API по умолчанию не ломать (аддитивные поля ок).

## Security

Уязвимости — по **[SECURITY.md](SECURITY.md)**, не в публичный issue если эксплуатируемо.
