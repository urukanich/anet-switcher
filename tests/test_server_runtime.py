from anet_switcher.server_runtime import (
    builtin_compose_yml,
    docker_compose_cmd,
    host_server_runtime,
    normalize_server_runtime,
    remote_server_action,
)


def test_normalize_server_runtime():
    assert normalize_server_runtime(None) == "systemd"
    assert normalize_server_runtime("DOCKER") == "docker"
    assert normalize_server_runtime("x") == "systemd"


def test_compose_helpers(base_cfg, tmp_path):
    base_cfg["anet_server_install_dir"] = str(tmp_path / "srv")
    base_cfg["anet_server_compose_dir"] = ""
    # config.py normally fills compose_dir; helper falls back
    from anet_switcher.server_runtime import compose_dir as cd

    d = cd({"anet_server_install_dir": str(tmp_path / "srv"), "anet_server_compose_dir": ""})
    assert d.endswith("compose")
    yml = builtin_compose_yml(base_cfg)
    assert "network_mode: host" in yml
    assert "working_dir: /etc/anet-server" in yml
    assert "NET_ADMIN" in yml
    assert "/dev/net/tun" in yml
    assert "--config" not in yml
    assert "anet-server" in yml
    cmd = docker_compose_cmd(
        {
            "anet_server_compose_dir": str(tmp_path / "compose"),
            "anet_server_docker_project": "anet-server",
        },
        "up",
        "-d",
    )
    assert "docker compose" in cmd and "up" in cmd and "-d" in cmd


def test_host_server_runtime_default_and_sqlite(base_cfg, tmp_path):
    base_cfg["server_runtime"] = "systemd"
    base_cfg["anet_server_config_db"] = str(tmp_path / "db.sqlite")
    assert host_server_runtime(base_cfg, "10.0.0.1") == "systemd"

    from anet_switcher.server_config_db import set_host_runtime

    assert set_host_runtime(base_cfg, "10.0.0.1", "docker")["ok"]
    assert host_server_runtime(base_cfg, "10.0.0.1") == "docker"


def test_remote_server_action_docker_vs_systemd(monkeypatch, base_cfg):
    calls = []

    def fake_run(host, port, user, key, cmd, timeout):
        calls.append(("run", cmd))
        return 0, "ok", ""

    def fake_sys(host, port, user, key, svc, action, timeout):
        calls.append(("sys", svc, action))
        return 0, "ok", ""

    monkeypatch.setattr("anet_switcher.server_runtime.run_remote_command", fake_run)
    monkeypatch.setattr("anet_switcher.server_runtime.systemd_remote_action", fake_sys)

    remote_server_action(
        base_cfg,
        "10.0.0.1",
        "restart",
        ssh_port=22,
        user="root",
        key_path=None,
        timeout=10,
        runtime="docker",
    )
    assert calls and calls[0][0] == "run" and "docker compose" in calls[0][1]

    calls.clear()
    remote_server_action(
        base_cfg,
        "10.0.0.1",
        "restart",
        ssh_port=22,
        user="root",
        key_path=None,
        timeout=10,
        runtime="systemd",
    )
    assert calls and calls[0][0] == "sys" and calls[0][2] == "restart"
