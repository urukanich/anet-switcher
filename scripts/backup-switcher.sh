#!/usr/bin/env bash
# Локальный бэкап артефактов anet-switcher (без SSH-ключей).
# Использование:
#   ./scripts/backup-switcher.sh [/path/to/out-dir]
#   ANET_SWITCHER_CONFIG=/opt/anet-client/switcher.toml ./scripts/backup-switcher.sh
set -euo pipefail

OUT_DIR="${1:-.}"
REPO_ROOT="$(cd "$(dirname "$0")/.." && pwd)"
mkdir -p "$OUT_DIR"
STAMP="$(date -u +%Y%m%d-%H%M%S)"
export ANET_BACKUP_OUT="$(cd "$OUT_DIR" && pwd)/anet-switcher-backup-${STAMP}.zip"

cd "$REPO_ROOT"
if [[ -x "$REPO_ROOT/.venv/bin/python" ]]; then
  PY="$REPO_ROOT/.venv/bin/python"
elif command -v python3 >/dev/null 2>&1; then
  PY=python3
else
  echo "python3 не найден" >&2
  exit 1
fi

"$PY" - <<'PY'
import os
from pathlib import Path

from anet_switcher.backup import build_backup_zip
from anet_switcher.config import load_config

cfg = load_config()
data, meta = build_backup_zip(cfg, include_client_toml=True)
out = Path(os.environ["ANET_BACKUP_OUT"])
if not meta.get("included"):
    raise SystemExit(f"нет файлов для архива: {meta}")
out.write_bytes(data)
print(out)
for i in meta["included"]:
    print(f"  + {i['arcname']} ({i['size']} bytes)")
for m in meta.get("missing") or []:
    print(f"  - missing: {m}")
print("note:", meta.get("note"))
PY
