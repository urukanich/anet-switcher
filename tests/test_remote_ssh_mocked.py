"""Q.2: unit remote_ssh с mock Paramiko / _ssh_client_connect."""

from __future__ import annotations

from unittest.mock import MagicMock

import pytest
from anet_switcher.remote_ssh import (
    run_remote_command,
    sftp_put_file,
    systemd_remote_action,
)


def test_run_remote_command_empty_raises():
    with pytest.raises(ValueError, match="пустая"):
        run_remote_command("10.0.0.1", 22, "root", None, "", 5.0)


def test_run_remote_command_missing_key(tmp_path):
    with pytest.raises(FileNotFoundError, match="SSH-ключ"):
        run_remote_command(
            "10.0.0.1",
            22,
            "root",
            str(tmp_path / "no-such-key"),
            "true",
            5.0,
        )


def test_run_remote_command_ok(monkeypatch):
    stdout = MagicMock()
    stdout.read.return_value = b"ok\n"
    stdout.channel.recv_exit_status.return_value = 0
    stderr = MagicMock()
    stderr.read.return_value = b""
    stdin = MagicMock()

    client = MagicMock()
    client.exec_command.return_value = (stdin, stdout, stderr)

    monkeypatch.setattr(
        "anet_switcher.remote_ssh.paramiko.SSHClient",
        lambda: client,
    )
    code, out, err = run_remote_command("10.0.0.1", 22, "root", None, "echo ok", 5.0)
    assert code == 0 and out == "ok\n" and err == ""
    client.connect.assert_called_once()
    client.exec_command.assert_called_once()
    client.close.assert_called_once()


def test_systemd_remote_action(monkeypatch):
    seen = {}

    def fake_run(host, port, user, key, cmd, timeout):
        seen["cmd"] = cmd
        return 0, "", ""

    monkeypatch.setattr("anet_switcher.remote_ssh.run_remote_command", fake_run)
    code, _, _ = systemd_remote_action("10.0.0.1", 22, "root", None, "anet-server", "restart", 10.0)
    assert code == 0
    assert "systemctl restart" in seen["cmd"] and "anet-server" in seen["cmd"]

    with pytest.raises(ValueError):
        systemd_remote_action("10.0.0.1", 22, "root", None, "anet-server", "reload", 10.0)


def test_sftp_put_file_ok(tmp_path, monkeypatch):
    local = tmp_path / "bin"
    local.write_bytes(b"hello-binary")

    sftp = MagicMock()
    sftp.stat.side_effect = OSError("missing")

    def fake_put(local_path, remote_path, callback=None):
        if callback:
            callback(12, 12)

    sftp.put.side_effect = fake_put
    client = MagicMock()
    client.open_sftp.return_value = sftp

    monkeypatch.setattr("anet_switcher.remote_ssh._ssh_client_connect", lambda *a, **k: client)

    hooks: list[tuple[int, int]] = []
    sftp_put_file(
        "10.0.0.1",
        22,
        "root",
        None,
        local,
        "/opt/anet/anet-server",
        30.0,
        mode=0o755,
        progress_hook=lambda tr, tot: hooks.append((tr, tot)),
    )
    sftp.put.assert_called_once()
    sftp.chmod.assert_called_once_with("/opt/anet/anet-server", 0o755)
    sftp.mkdir.assert_called()  # parent dirs
    sftp.close.assert_called_once()
    client.close.assert_called_once()
    assert hooks == [(12, 12)]
