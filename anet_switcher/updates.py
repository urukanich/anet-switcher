"""
Проверка обновлений ANet: тег в файле рядом с бинарником vs последний релиз на GitHub.

На серверах каталог установки по умолчанию /root/server (см. anet_server_install_dir): бинарник и anet.tag;
отсутствие файла тега по SSH трактуется как у клиента — update_required: true.
Клиент на хосте свитчера — systemd-юнит anet_service_name; при apply — stop/start
вокруг замены бинарника и тега. Конфиги (server.toml, client.toml и т.д.) этим модулем не изменяются;
POST /updates/apply (updates_apply.py) обновляет только бинарники и файл тега, не трогая конфигурацию.
"""

from __future__ import annotations

import logging
import shlex
import threading
import time
from pathlib import Path

import httpx
from packaging.version import InvalidVersion, Version

from anet_switcher.remote_ssh import hosts_from_servers, run_remote_command

log = logging.getLogger("anet-switcher.updates")

_github_cache_lock = threading.Lock()
_github_cache: dict = {
    "tag": None,
    "fetched_at": 0.0,
    "error": None,
    "last_request_from_cache": False,
}


def invalidate_github_release_cache() -> None:
    """Сброс кэша releases/latest после успешного apply."""
    with _github_cache_lock:
        _github_cache["tag"] = None
        _github_cache["fetched_at"] = 0.0
        _github_cache["error"] = None
        _github_cache["last_request_from_cache"] = False


def normalize_tag(s: str) -> str:
    """Обрезка пробелов и ведущего «v» для сравнения."""
    t = (s or "").strip()
    if len(t) >= 2 and t[0] in "vV" and (t[1].isdigit() or t[1] == "."):
        t = t[1:].strip()
    return t


def read_version_tag_file(path: Path) -> str | None:
    """
    Одна строка тега из файла. Файла нет или пусто после trim — None
    (интерпретируется как «нужно обновление»).
    """
    try:
        if not path.is_file():
            return None
        text = path.read_text(encoding="utf-8", errors="replace")
        line = (text.splitlines()[0] if text else "").strip()
        return line if line else None
    except OSError as e:
        log.warning("Не удалось прочитать %s: %s", path, e)
        return None


def _parse_version(s: str) -> Version | None:
    n = normalize_tag(s)
    if not n:
        return None
    try:
        return Version(n)
    except InvalidVersion:
        return None


def _tag_parse_diagnostics(local: str | None, latest: str | None) -> dict:
    """Разбор тегов для include_diagnostics (без раздувания основного ответа)."""
    return {
        "normalized_local": normalize_tag(local) if local else None,
        "normalized_latest": normalize_tag(latest) if latest else None,
        "local_semver_ok": _parse_version(local) is not None if local else None,
        "latest_semver_ok": _parse_version(latest) is not None if latest else None,
    }


def compare_local_to_remote(local: str | None, remote: str | None) -> tuple[bool | None, str | None]:
    """
    Нужно ли обновление относительно remote.
    local is None — нет файла/пусто → True (нужно обновить).
    remote is None — неизвестно → (None, причина).
    """
    if local is None:
        return True, "нет файла с тегом или он пуст"
    if remote is None:
        return None, "неизвестен тег на GitHub"

    lv = _parse_version(local)
    rv = _parse_version(remote)
    if lv is not None and rv is not None:
        if lv < rv:
            return True, f"локально {local!r} < релиз {remote!r}"
        if lv == rv:
            return False, None
        return False, None

    # fallback: точное совпадение нормализованных строк
    if normalize_tag(local) == normalize_tag(remote):
        return False, None
    return True, f"теги различаются (семвер не распознан): {local!r} vs {remote!r}"


def fetch_latest_github_tag(
    repo: str,
    timeout: float,
    token: str | None,
    cache_sec: int,
) -> tuple[str | None, str | None]:
    """
    repo: «owner/name», например ZeroTworu/anet.
    Возвращает (tag_name или None, сообщение об ошибке или None).
    """
    repo = (repo or "").strip().strip("/")
    if not repo or "/" not in repo:
        with _github_cache_lock:
            _github_cache["last_request_from_cache"] = False
        return None, "некорректный anet_github_repo (нужно owner/name)"

    now = time.time()
    with _github_cache_lock:
        if (
            _github_cache["tag"]
            and _github_cache["error"] is None
            and (now - _github_cache["fetched_at"]) < max(0, cache_sec)
        ):
            _github_cache["last_request_from_cache"] = True
            return _github_cache["tag"], None
        _github_cache["last_request_from_cache"] = False

    url = f"https://api.github.com/repos/{repo}/releases/latest"
    headers = {
        "Accept": "application/vnd.github+json",
        "X-GitHub-Api-Version": "2022-11-28",
    }
    if token:
        headers["Authorization"] = f"Bearer {token.strip()}"

    try:
        r = httpx.get(url, headers=headers, timeout=timeout)
        if r.status_code == 404:
            msg = "релизы не найдены (404)"
            with _github_cache_lock:
                _github_cache["tag"] = None
                _github_cache["fetched_at"] = now
                _github_cache["error"] = msg
                _github_cache["last_request_from_cache"] = False
            return None, msg
        r.raise_for_status()
        data = r.json()
        tag = (data.get("tag_name") or "").strip() or None
        with _github_cache_lock:
            _github_cache["tag"] = tag
            _github_cache["fetched_at"] = now
            _github_cache["error"] = None if tag else "пустой tag_name в ответе"
            _github_cache["last_request_from_cache"] = False
        if not tag:
            return None, "пустой tag_name в ответе GitHub"
        return tag, None
    except Exception as e:
        log.warning("GitHub releases/latest: %s", e)
        with _github_cache_lock:
            _github_cache["error"] = str(e)
            _github_cache["last_request_from_cache"] = False
        return None, str(e)


def _ssh_stderr_suggests_missing_file(code: int, err: str, out: str) -> bool:
    """cat без файла на Ubuntu обычно: exit 1 и «No such file or directory» в stderr."""
    if code == 0:
        return False
    msg = f"{err or ''}\n{out or ''}".lower()
    return "no such file" in msg or "cannot stat" in msg


def read_remote_tag_file(
    host: str,
    ssh_port: int,
    user: str,
    key_path: str | None,
    remote_path: str,
    timeout: float,
) -> tuple[str | None, str | None]:
    """
    SSH: cat файла. (содержимое первой строки или None, ошибка или None).
    Файла нет — (None, None), как у локального read_version_tag_file: дальше compare_local_to_remote → нужен апдейт.
    """
    path = (remote_path or "").strip()
    if not path:
        return None, "пустой путь к файлу тега на сервере"
    cmd = f"cat {shlex.quote(path)}"
    try:
        code, out, err = run_remote_command(host, ssh_port, user, key_path, cmd, timeout)
        if code != 0:
            if _ssh_stderr_suggests_missing_file(code, err or "", out or ""):
                return None, None
            return None, (err or out or f"exit {code}").strip() or f"exit {code}"
        line = (out.splitlines()[0] if out else "").strip()
        return (line if line else None), None
    except Exception as e:
        return None, str(e)


def build_updates_report(cfg: dict, *, diagnostics: bool = False) -> dict:
    repo = (cfg.get("anet_github_repo") or "ZeroTworu/anet").strip()
    timeout = float(max(5, cfg.get("github_api_timeout_sec", 30)))
    cache_sec = int(max(0, cfg.get("github_releases_cache_sec", 300)))
    token = (cfg.get("github_token") or "").strip() or None

    latest, gh_err = fetch_latest_github_tag(repo, timeout, token, cache_sec)

    out: dict = {
        "github": {
            "repo": repo,
            "latest_tag": latest,
            "error": gh_err,
        },
        "anet_server_install_dir": (cfg.get("anet_server_install_dir") or "").strip().rstrip("/"),
        "client": None,
        "servers": [],
        "update_required": None,
    }

    client_file = (cfg.get("anet_client_version_file") or "").strip()
    if not client_file:
        out["client"] = {
            "configured": False,
            "version_file": None,
            "local_tag": None,
            "update_required": None,
            "detail": "не задан anet_client_version_file",
        }
    else:
        p = Path(client_file).expanduser()
        local = read_version_tag_file(p)
        need, detail = compare_local_to_remote(local, latest)
        out["client"] = {
            "configured": True,
            "version_file": str(p),
            "local_tag": local,
            "latest_tag": latest,
            "update_required": need,
            "detail": detail,
        }

    server_file = (cfg.get("anet_server_version_file") or "").strip()
    hosts = sorted(hosts_from_servers(list(cfg.get("servers") or [])))

    if not hosts:
        out["servers"] = []
    elif not server_file:
        for h in hosts:
            out["servers"].append(
                {
                    "host": h,
                    "configured": False,
                    "version_file": None,
                    "local_tag": None,
                    "latest_tag": latest,
                    "update_required": None,
                    "detail": "не задан anet_server_version_file",
                    "skipped": True,
                }
            )
    elif not cfg.get("remote_management_enabled"):
        for h in hosts:
            out["servers"].append(
                {
                    "host": h,
                    "configured": True,
                    "version_file": server_file,
                    "local_tag": None,
                    "latest_tag": latest,
                    "update_required": None,
                    "detail": "remote_management_enabled=false, проверка по SSH отключена",
                    "skipped": True,
                }
            )
    else:
        ssh_port = int(cfg.get("ssh_port", 22))
        user = cfg.get("ssh_remote_user") or "root"
        key_path = cfg.get("ssh_key_path")
        exec_timeout = float(max(5, cfg.get("ssh_exec_timeout_sec", 120)))
        for h in hosts:
            t_cat = time.perf_counter()
            local, err = read_remote_tag_file(h, ssh_port, user, key_path, server_file, min(exec_timeout, 60.0))
            cat_ms = int((time.perf_counter() - t_cat) * 1000)
            if err:
                row = {
                    "host": h,
                    "configured": True,
                    "version_file": server_file,
                    "local_tag": local,
                    "latest_tag": latest,
                    "update_required": None,
                    "detail": err,
                    "error": err,
                }
                if diagnostics:
                    row["remote_read_ms"] = cat_ms
                out["servers"].append(row)
                continue
            need, detail = compare_local_to_remote(local, latest)
            row = {
                "host": h,
                "configured": True,
                "version_file": server_file,
                "local_tag": local,
                "latest_tag": latest,
                "update_required": need,
                "detail": detail,
            }
            if diagnostics:
                row["remote_read_ms"] = cat_ms
                row["tag_parse"] = _tag_parse_diagnostics(local, latest)
            out["servers"].append(row)

    flags: list[bool | None] = []
    if out["client"] and out["client"].get("configured"):
        flags.append(out["client"]["update_required"])
    for s in out["servers"]:
        if s.get("skipped") or s.get("error"):
            if s.get("error"):
                flags.append(None)
            continue
        if s.get("configured") and "update_required" in s:
            flags.append(s["update_required"])

    if True in flags:
        out["update_required"] = True
    elif flags and all(f is False for f in flags):
        out["update_required"] = False
    else:
        out["update_required"] = None

    if diagnostics:
        now = time.time()
        releases_url = f"https://api.github.com/repos/{repo}/releases/latest"
        with _github_cache_lock:
            fa = float(_github_cache.get("fetched_at") or 0)
            diag = {
                "github": {
                    "releases_latest_url": releases_url,
                    "cache_fetched_at": fa if fa else None,
                    "cache_age_sec": round(now - fa, 3) if fa else None,
                    "last_request_served_from_cache": bool(_github_cache.get("last_request_from_cache")),
                    "cached_tag": _github_cache.get("tag"),
                    "cached_error": _github_cache.get("error"),
                    "github_token_configured": bool(token),
                    "github_api_timeout_sec": timeout,
                    "github_releases_cache_sec": cache_sec,
                },
                "client_tags": _tag_parse_diagnostics(
                    (out.get("client") or {}).get("local_tag") if (out.get("client") or {}).get("configured") else None,
                    latest,
                ),
            }
        clin = out.get("client") or {}
        if clin.get("configured") and clin.get("version_file"):
            cf: dict = {}
            try:
                vp = Path(str(clin["version_file"])).expanduser()
                if vp.is_file():
                    st = vp.stat()
                    cf["mtime_unix"] = round(st.st_mtime, 3)
                    cf["size_bytes"] = st.st_size
                else:
                    cf["file_exists"] = False
            except OSError as e:
                cf["stat_error"] = str(e)
            diag["client_version_file"] = cf
        out["diagnostics"] = diag

    return out
