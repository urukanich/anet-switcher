"""Применение обновлений ANet: скачивание релиза с GitHub, замена бинарников и файла тега, systemd."""

from __future__ import annotations

import logging
import os
import shlex
import shutil
import tempfile
import threading
import time
import zipfile
from collections.abc import Callable
from pathlib import Path
from urllib.parse import quote

import httpx

from anet_switcher.checker import client_service_action
from anet_switcher.remote_ssh import run_remote_command, sftp_put_file
from anet_switcher.server_runtime import remote_server_action
from anet_switcher.updates import invalidate_github_release_cache, normalize_tag

log = logging.getLogger("anet-switcher.updates_apply")

# Один активный apply на процесс: синхронный POST и фоновый поток делят тот же слот.
_apply_slot_lock = threading.Lock()
_apply_slot_busy = False


def try_reserve_apply_slot() -> bool:
    """True, если слот заняли; False — уже идёт другой apply (sync или background)."""
    global _apply_slot_busy
    with _apply_slot_lock:
        if _apply_slot_busy:
            return False
        _apply_slot_busy = True
        return True


def release_apply_slot() -> None:
    global _apply_slot_busy
    with _apply_slot_lock:
        _apply_slot_busy = False


def apply_is_running() -> bool:
    """Занят ли слот apply (в т.ч. синхронный POST без background)."""
    with _apply_slot_lock:
        return _apply_slot_busy


_apply_status_lock = threading.Lock()
_apply_status: dict = {
    "running": False,
    "phase": "idle",
    "message": "Обновление не выполняется",
    "target": None,
    "version": None,
    "tag": None,
    "servers_total": 0,
    "servers_done": 0,
    "current_host": None,
    "sftp_transferred": None,
    "sftp_total": None,
    "started_at": None,
    "finished_at": None,
    "result": None,
    "last_error": None,
    "http_status": None,
}


def get_apply_status() -> dict:
    with _apply_status_lock:
        out = dict(_apply_status)
    out["slot_busy"] = apply_is_running()
    return out


def _apply_status_update(**kwargs: object) -> None:
    with _apply_status_lock:
        _apply_status.update(kwargs)


def _apply_progress_sink(payload: dict) -> None:
    """Адаптер progress_sink(dict) → kwargs для _apply_status_update."""
    _apply_status_update(**payload)


def try_begin_background_apply(
    cfg: dict,
    target: str,
    version: str,
    server_hosts: list[str] | None,
) -> bool:
    """
    Занять глобальный слот apply; инициализировать статус; запустить поток.
    False — уже выполняется другой apply (любой режим).
    """
    if not try_reserve_apply_slot():
        return False
    try:
        with _apply_status_lock:
            _apply_status.clear()
            _apply_status.update(
                {
                    "running": True,
                    "phase": "starting",
                    "message": "Старт обновления",
                    "target": target,
                    "version": version,
                    "tag": None,
                    "servers_total": len(server_hosts) if server_hosts else 0,
                    "servers_done": 0,
                    "current_host": None,
                    "sftp_transferred": None,
                    "sftp_total": None,
                    "started_at": time.time(),
                    "finished_at": None,
                    "result": None,
                    "last_error": None,
                    "http_status": None,
                }
            )
        start_apply_in_thread(cfg, target, version, server_hosts)
    except Exception:
        release_apply_slot()
        raise
    return True


def start_apply_in_thread(
    cfg: dict,
    target: str,
    version: str,
    server_hosts: list[str] | None,
) -> None:
    def worker() -> None:
        try:
            try:
                result = run_apply(cfg, target, version, server_hosts, progress_sink=_apply_progress_sink)
                ok = bool(result.get("ok"))
                _apply_status_update(
                    running=False,
                    phase="completed" if ok else "failed",
                    message="Готово" if ok else (result.get("error") or "ошибка"),
                    finished_at=time.time(),
                    result=result,
                    http_status=200 if ok else 500,
                    last_error=None if ok else (result.get("error") or "ошибка"),
                    current_host=None,
                    sftp_transferred=None,
                    sftp_total=None,
                )
                try:
                    from anet_switcher.events import emit as emit_event

                    emit_event(
                        "apply",
                        ok,
                        {
                            "target": target,
                            "version": version,
                            "tag": result.get("tag"),
                            "error": result.get("error"),
                            "background": True,
                        },
                        cfg=cfg,
                    )
                except Exception as ev_e:
                    log.warning("emit apply: %s", ev_e)
            except Exception as e:
                log.exception("фоновое обновление: %s", e)
                _apply_status_update(
                    running=False,
                    phase="failed",
                    message=str(e),
                    finished_at=time.time(),
                    last_error=str(e),
                    result={"ok": False, "error": str(e), "tag": None, "client": None, "servers": []},
                    http_status=500,
                    current_host=None,
                    sftp_transferred=None,
                    sftp_total=None,
                )
                try:
                    from anet_switcher.events import emit as emit_event

                    emit_event(
                        "apply",
                        False,
                        {
                            "target": target,
                            "version": version,
                            "error": str(e),
                            "background": True,
                        },
                        cfg=cfg,
                    )
                except Exception as ev_e:
                    log.warning("emit apply: %s", ev_e)
        finally:
            release_apply_slot()

    try:
        threading.Thread(target=worker, name="anet-apply", daemon=True).start()
    except Exception:
        release_apply_slot()
        raise


def _github_headers(token: str | None) -> dict:
    h = {
        "Accept": "application/vnd.github+json",
        "X-GitHub-Api-Version": "2022-11-28",
    }
    if token:
        h["Authorization"] = f"Bearer {token.strip()}"
    return h


def coerce_release_tag_for_api(version_spec: str) -> str:
    """0.5.1 → v0.5.1 для GitHub API releases/tags/…"""
    s = (version_spec or "").strip()
    if s.lower() == "latest":
        return s
    if s and s[0].isdigit():
        return f"v{s}"
    return s


def fetch_github_release_json(
    repo: str,
    version_spec: str,
    token: str | None,
    timeout: float,
) -> tuple[dict | None, str | None]:
    repo = (repo or "").strip().strip("/")
    if not repo or "/" not in repo:
        return None, "некорректный anet_github_repo"
    vs = (version_spec or "").strip().lower()
    if vs == "latest":
        url = f"https://api.github.com/repos/{repo}/releases/latest"
    else:
        tag = coerce_release_tag_for_api(version_spec.strip())
        url = f"https://api.github.com/repos/{repo}/releases/tags/{quote(tag)}"
    try:
        r = httpx.get(url, headers=_github_headers(token), timeout=timeout)
        if r.status_code == 404:
            return None, f"релиз не найден (404): {url}"
        r.raise_for_status()
        return r.json(), None
    except Exception as e:
        log.warning("GitHub release: %s", e)
        return None, str(e)


def asset_browser_url(release: dict, asset_name: str) -> str | None:
    for a in release.get("assets") or []:
        if a.get("name") == asset_name:
            return (a.get("browser_download_url") or "").strip() or None
    return None


def download_to_path(url: str, dest: Path, token: str | None, timeout: float) -> None:
    headers = {}
    if token:
        headers["Authorization"] = f"Bearer {token.strip()}"
    with httpx.stream("GET", url, headers=headers, follow_redirects=True, timeout=timeout) as r:
        r.raise_for_status()
        dest.parent.mkdir(parents=True, exist_ok=True)
        with open(dest, "wb") as f:
            for chunk in r.iter_bytes(chunk_size=1024 * 256):
                f.write(chunk)


def detect_linux_zip_arch(cfg: dict) -> str:
    override = (cfg.get("updates_linux_arch_override") or "").strip().lower()
    if override in ("amd64", "arm64"):
        return override
    import platform

    m = platform.machine().lower()
    if m in ("x86_64", "amd64"):
        return "amd64"
    if m in ("aarch64", "arm64"):
        return "arm64"
    raise ValueError(f'архитектура {m!r}: задайте updates_linux_arch_override = "amd64" или "arm64"')


def extract_zip_entry_named(zip_path: Path, base_name: str, dest_path: Path) -> None:
    """Из zip извлекает первый член с именем base_name (без учёта пути в архиве)."""
    dest_path.parent.mkdir(parents=True, exist_ok=True)
    tmp = dest_path.with_suffix(dest_path.suffix + ".new")
    with zipfile.ZipFile(zip_path) as zf:
        member = None
        for n in zf.namelist():
            if n.endswith("/"):
                continue
            if Path(n).name == base_name:
                member = n
                break
        if not member:
            raise ValueError(f"в {zip_path.name} нет файла {base_name!r}")
        with zf.open(member) as zsrc, open(tmp, "wb") as out:
            shutil.copyfileobj(zsrc, out)
    tmp.chmod(0o755)
    os.replace(tmp, dest_path)


def apply_client(
    cfg: dict,
    release: dict,
    tag_name: str,
    ver_flat: str,
    progress_sink: Callable[[dict], None] | None = None,
) -> dict:
    def _pc(**kw: object) -> None:
        if progress_sink:
            progress_sink(dict(kw))

    install_dir = Path((cfg.get("anet_client_install_dir") or "").strip() or "/opt/anet-client").expanduser()
    bin_name = (cfg.get("anet_client_binary_name") or "anet-client").strip()
    vf = (cfg.get("anet_client_version_file") or "").strip()
    svc = (cfg.get("anet_service_name") or "anet-client").strip()
    arch = detect_linux_zip_arch(cfg)
    asset_name = f"client-linux-{arch}_{ver_flat}.zip"
    url = asset_browser_url(release, asset_name)
    if not url:
        return {"ok": False, "error": f"нет asset {asset_name!r} в релизе {tag_name!r}"}

    dl_timeout = float(max(30, cfg.get("github_download_timeout_sec", 300)))
    token = (cfg.get("github_token") or "").strip() or None
    bin_path = install_dir / bin_name

    stopped = False
    try:
        _pc(phase="client_stop", message=f"Остановка {svc}")
        ok, msg = client_service_action(cfg, "stop", timeout_sec=90.0)
        if not ok:
            return {"ok": False, "error": f"client stop: {msg}"}
        stopped = True

        with tempfile.TemporaryDirectory(prefix="anet-switcher-") as td:
            zpath = Path(td) / asset_name
            log.info("Скачивание клиента %s", asset_name)
            _pc(phase="download_client_zip", message=f"Скачивание {asset_name}")
            download_to_path(url, zpath, token, dl_timeout)
            _pc(phase="apply_client_binary", message="Распаковка и установка бинарника клиента")
            extract_zip_entry_named(zpath, bin_name, bin_path)

        if vf:
            _pc(phase="apply_client_tag", message="Запись файла тега клиента")
            Path(vf).expanduser().parent.mkdir(parents=True, exist_ok=True)
            Path(vf).expanduser().write_text(tag_name.strip() + "\n", encoding="utf-8")

        return {"ok": True, "tag": tag_name, "binary": str(bin_path), "version_file": vf or None}
    except Exception as e:
        log.exception("apply_client: %s", e)
        return {"ok": False, "error": str(e)}
    finally:
        if stopped:
            ok_s, msg_s = client_service_action(cfg, "start", timeout_sec=90.0)
            if not ok_s:
                log.error("client start после обновления клиента: %s", msg_s)


def install_local_client_from_release_for_bootstrap(
    cfg: dict,
    release: dict,
    tag_name: str,
    ver_flat: str,
) -> dict:
    """
    Установка бинарника anet-client с релиза на машину свитчера (без проверки updates_apply_enabled).
    systemctl stop/start: ошибки stop игнорируются (юнита ещё нет); start в конце — предупреждение в лог при сбое.
    """
    install_dir = Path((cfg.get("anet_client_install_dir") or "").strip() or "/opt/anet-client").expanduser()
    bin_name = (cfg.get("anet_client_binary_name") or "anet-client").strip()
    vf = (cfg.get("anet_client_version_file") or "").strip()
    arch = detect_linux_zip_arch(cfg)
    asset_name = f"client-linux-{arch}_{ver_flat}.zip"
    url = asset_browser_url(release, asset_name)
    if not url:
        return {"ok": False, "error": f"нет asset {asset_name!r} в релизе {tag_name!r}"}

    dl_timeout = float(max(30, cfg.get("github_download_timeout_sec", 300)))
    token = (cfg.get("github_token") or "").strip() or None
    bin_path = install_dir / bin_name

    try:
        ok_stop, msg_stop = client_service_action(cfg, "stop", timeout_sec=90.0)
        if not ok_stop:
            log.info("bootstrap client: stop пропущен или неуспешен: %s", msg_stop)

        install_dir.mkdir(parents=True, exist_ok=True)
        with tempfile.TemporaryDirectory(prefix="anet-switcher-bootstrap-client-") as td:
            zpath = Path(td) / asset_name
            log.info("Скачивание клиента %s (bootstrap)", asset_name)
            download_to_path(url, zpath, token, dl_timeout)
            extract_zip_entry_named(zpath, bin_name, bin_path)

        if vf:
            Path(vf).expanduser().parent.mkdir(parents=True, exist_ok=True)
            Path(vf).expanduser().write_text(tag_name.strip() + "\n", encoding="utf-8")

        return {"ok": True, "tag": tag_name, "binary": str(bin_path), "version_file": vf or None}
    except Exception as e:
        log.exception("install_local_client_from_release_for_bootstrap: %s", e)
        return {"ok": False, "error": str(e)}
    finally:
        ok_s, msg_s = client_service_action(cfg, "start", timeout_sec=90.0)
        if not ok_s:
            log.warning("bootstrap client: start после установки: %s", msg_s)


def apply_server_host(
    cfg: dict,
    host: str,
    tag_name: str,
    local_server_binary: Path,
    progress_sink: Callable[[dict], None] | None = None,
) -> dict:
    def _ps(**kw: object) -> None:
        if progress_sink:
            progress_sink(dict(kw))

    install_dir = (cfg.get("anet_server_install_dir") or "/root/server").strip().rstrip("/")
    bin_name = (cfg.get("anet_server_binary_name") or "anet-server").strip()
    tag_file = (cfg.get("anet_server_version_file") or "").strip() or str(Path(install_dir) / "anet.tag")
    ssh_port = int(cfg.get("ssh_port", 22))
    user = cfg.get("ssh_remote_user") or "root"
    key_path = cfg.get("ssh_key_path")
    timeout = float(max(5, cfg.get("ssh_exec_timeout_sec", 120)))
    tmo = min(timeout, 180.0)

    remote_bin = f"{install_dir}/{bin_name}"
    remote_new = f"{install_dir}/{bin_name}.new"
    stopped = False
    try:
        _ps(phase="server_stop", message=f"{host}: stop anet-server", current_host=host)
        code, out, err = remote_server_action(
            cfg, host, "stop", ssh_port=ssh_port, user=user, key_path=key_path, timeout=tmo
        )
        if code != 0:
            return {"host": host, "ok": False, "error": (err or out or f"stop exit {code}").strip()}
        stopped = True

        _ps(phase="server_mkdir", message=f"{host}: подготовка каталога", current_host=host)
        code, _, e2 = run_remote_command(host, ssh_port, user, key_path, f"mkdir -p {shlex.quote(install_dir)}", tmo)
        if code != 0:
            return {"host": host, "ok": False, "error": (e2 or f"mkdir exit {code}").strip()}

        def _hook_bin(tr: int, tot: int) -> None:
            _ps(
                phase="sftp_binary",
                message=f"{host}: загрузка {bin_name}",
                current_host=host,
                sftp_transferred=tr,
                sftp_total=tot,
            )

        hook_bin = _hook_bin if progress_sink else None
        sftp_put_file(
            host,
            ssh_port,
            user,
            key_path,
            local_server_binary,
            remote_new,
            tmo,
            mode=0o755,
            progress_hook=hook_bin,
        )
        _ps(
            phase="server_mv_binary",
            message=f"{host}: активация бинарника",
            current_host=host,
            sftp_transferred=None,
            sftp_total=None,
        )
        mv_cmd = f"mv -f {shlex.quote(remote_new)} {shlex.quote(remote_bin)} && chmod 755 {shlex.quote(remote_bin)}"
        code, out, err = run_remote_command(host, ssh_port, user, key_path, mv_cmd, tmo)
        if code != 0:
            return {"host": host, "ok": False, "error": (err or out or f"mv exit {code}").strip()}

        with tempfile.NamedTemporaryFile("w", delete=False, encoding="utf-8") as tf:
            tf.write(tag_name.strip() + "\n")
            tpath = Path(tf.name)
        try:

            def _hook_tag(tr: int, tot: int) -> None:
                _ps(
                    phase="sftp_tag",
                    message=f"{host}: загрузка anet.tag",
                    current_host=host,
                    sftp_transferred=tr,
                    sftp_total=tot,
                )

            hook_tag = _hook_tag if progress_sink else None
            sftp_put_file(
                host,
                ssh_port,
                user,
                key_path,
                tpath,
                tag_file,
                min(tmo, 60.0),
                mode=0o644,
                progress_hook=hook_tag,
            )
        finally:
            tpath.unlink(missing_ok=True)

        return {"host": host, "ok": True, "tag": tag_name, "binary": remote_bin, "version_file": tag_file}
    except Exception as e:
        log.exception("apply_server %s: %s", host, e)
        return {"host": host, "ok": False, "error": str(e)}
    finally:
        if stopped:
            code, _, err = remote_server_action(
                cfg, host, "start", ssh_port=ssh_port, user=user, key_path=key_path, timeout=tmo
            )
            if code != 0:
                log.error("SSH start %s после apply: %s", host, err)


def run_apply(
    cfg: dict,
    target: str,
    version: str,
    server_hosts: list[str] | None,
    progress_sink: Callable[[dict], None] | None = None,
) -> dict:
    """
    target: client | servers | both
    server_hosts: список хостов из конфига или None = все
    progress_sink: обновление статуса для GET /updates/apply/status (фоновый apply).
    """

    def _p(**kw: object) -> None:
        if progress_sink:
            progress_sink(dict(kw))

    repo = (cfg.get("anet_github_repo") or "ZeroTworu/anet").strip()
    api_timeout = float(max(5, cfg.get("github_api_timeout_sec", 30)))
    dl_timeout = float(max(30, cfg.get("github_download_timeout_sec", 300)))
    token = (cfg.get("github_token") or "").strip() or None

    _p(phase="fetch_release", message="Запрос релиза GitHub API")
    release, err = fetch_github_release_json(repo, version, token, api_timeout)
    if err or not release:
        return {"ok": False, "error": err or "нет данных релиза", "tag": None, "client": None, "servers": []}

    tag_name = (release.get("tag_name") or "").strip()
    if not tag_name:
        return {"ok": False, "error": "пустой tag_name в релизе", "tag": None, "client": None, "servers": []}
    ver_flat = normalize_tag(tag_name)
    _p(phase="release_ready", message=f"Релиз {tag_name}", tag=tag_name)

    out: dict = {
        "ok": True,
        "tag": tag_name,
        "client": None,
        "servers": [],
    }

    client_attempted = False
    if target in ("client", "both"):
        if not (cfg.get("anet_client_version_file") or "").strip():
            out["client"] = {"ok": False, "error": "не задан anet_client_version_file"}
            out["ok"] = False
        else:
            client_attempted = True
            out["client"] = apply_client(cfg, release, tag_name, ver_flat, progress_sink=progress_sink)
            if not out["client"].get("ok"):
                out["ok"] = False

    skip_servers = (
        target == "both" and client_attempted and isinstance(out.get("client"), dict) and not out["client"].get("ok")
    )

    if target in ("servers", "both") and not skip_servers:
        hosts = server_hosts or []
        if not hosts:
            out["servers"] = []
            if target == "servers":
                out["ok"] = False
                out["error"] = out.get("error") or "нет хостов для обновления (servers пуст)"
        else:
            srv_name = f"server_{ver_flat}.zip"
            url = asset_browser_url(release, srv_name)
            if not url:
                out["ok"] = False
                err_s = f"нет asset {srv_name!r} в релизе"
                prev = out.get("error") or ""
                out["error"] = (prev + "; " if prev else "") + err_s
                for h in hosts:
                    out["servers"].append({"host": h, "ok": False, "error": err_s})
            else:
                bin_remote_name = (cfg.get("anet_server_binary_name") or "anet-server").strip()
                try:
                    with tempfile.TemporaryDirectory(prefix="anet-switcher-srv-") as td:
                        zpath = Path(td) / srv_name
                        log.info("Скачивание %s", srv_name)
                        _p(phase="download_server_zip", message=f"Скачивание {srv_name}")
                        download_to_path(url, zpath, token, dl_timeout)
                        _p(phase="extract_server_zip", message="Распаковка server zip")
                        extract_zip_entry_named(zpath, bin_remote_name, Path(td) / bin_remote_name)
                        local_bin = Path(td) / bin_remote_name
                        n = len(hosts)
                        for idx, h in enumerate(hosts):
                            _p(
                                phase="server_host",
                                message=f"Сервер {h} ({idx + 1}/{n})",
                                current_host=h,
                                servers_done=idx,
                                sftp_transferred=None,
                                sftp_total=None,
                            )
                            r = apply_server_host(cfg, h, tag_name, local_bin, progress_sink=progress_sink)
                            out["servers"].append(r)
                            _p(servers_done=len(out["servers"]))
                            if not r.get("ok"):
                                out["ok"] = False
                except Exception as e:
                    log.exception("apply servers: %s", e)
                    out["ok"] = False
                    msg = str(e)
                    prev = out.get("error") or ""
                    out["error"] = (prev + "; " if prev else "") + msg
                    for h in hosts:
                        if not any(s.get("host") == h for s in out["servers"]):
                            out["servers"].append({"host": h, "ok": False, "error": msg})

    if out.get("ok"):
        invalidate_github_release_cache()
    return out
