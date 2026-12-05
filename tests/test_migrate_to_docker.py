from anet_switcher.migrate_to_docker import migrate_one_host, run_migrate_to_docker


def test_migrate_rejects_unknown_host(base_cfg):
    base_cfg["servers"] = ["10.0.0.1:8443"]
    out = run_migrate_to_docker(base_cfg, ["10.0.0.99"], dry_run=True)
    assert out["ok"] is False
    assert out.get("error_code") == "host_not_in_servers"


def test_migrate_empty_servers(base_cfg):
    base_cfg["servers"] = []
    out = run_migrate_to_docker(base_cfg, None, dry_run=True)
    assert out["ok"] is False


def test_migrate_dry_run_plan(monkeypatch, base_cfg):
    base_cfg["servers"] = ["10.0.0.1:8443"]

    def fake_run(host, port, user, key, cmd, timeout):
        return 0, "DOCKER=1\nCOMPOSE=1\nBIN=1\nTOML=1\n", ""

    monkeypatch.setattr("anet_switcher.migrate_to_docker.run_remote_command", fake_run)
    monkeypatch.setattr("anet_switcher.migrate_to_docker.host_server_runtime", lambda cfg, h: "systemd")

    out = run_migrate_to_docker(base_cfg, ["10.0.0.1"], dry_run=True)
    assert out["ok"] is True
    assert out["dry_run"] is True
    assert out["results"][0]["ok"] is True
    assert out["results"][0].get("dry_run") is True
    steps = [s["step"] for s in out["results"][0]["steps"]]
    assert "probe" in steps and "plan" in steps


def test_migrate_requires_compose_plugin(monkeypatch, base_cfg):
    base_cfg["servers"] = ["10.0.0.1:8443"]

    def fake_run(host, port, user, key, cmd, timeout):
        return 0, "DOCKER=1\nCOMPOSE=0\nBIN=1\nTOML=1\n", ""

    monkeypatch.setattr("anet_switcher.migrate_to_docker.run_remote_command", fake_run)
    monkeypatch.setattr("anet_switcher.migrate_to_docker.host_server_runtime", lambda cfg, h: "systemd")

    out = migrate_one_host(base_cfg, "10.0.0.1", dry_run=False, install_docker=False)
    assert out["ok"] is False
    assert out.get("error_code") == "docker_or_compose_missing"
    assert "compose" in (out.get("error") or "").lower()


def test_migrate_dry_run_plans_install_docker(monkeypatch, base_cfg):
    base_cfg["servers"] = ["10.0.0.1:8443"]

    def fake_run(host, port, user, key, cmd, timeout):
        return 0, "DOCKER=0\nCOMPOSE=0\nBIN=1\nTOML=1\n", ""

    monkeypatch.setattr("anet_switcher.migrate_to_docker.run_remote_command", fake_run)
    monkeypatch.setattr("anet_switcher.migrate_to_docker.host_server_runtime", lambda cfg, h: "systemd")

    out = migrate_one_host(base_cfg, "10.0.0.1", dry_run=True, install_docker=True)
    assert out["ok"] is True
    steps = [s["step"] for s in out.get("steps") or []]
    assert "plan_install_docker" in steps
    assert "plan" in steps


def test_migrate_install_docker_then_ok(monkeypatch, base_cfg, tmp_path):
    base_cfg["servers"] = ["10.0.0.1:8443"]
    probes = [
        "DOCKER=0\nCOMPOSE=0\nBIN=1\nTOML=1\n",
        "DOCKER=1\nCOMPOSE=1\nBIN=1\nTOML=1\n",
    ]
    calls = []

    def fake_run(host, port, user, key, cmd, timeout):
        calls.append(cmd)
        if "DOCKER=" in cmd:
            return 0, probes.pop(0), ""
        if "bash /tmp/anet-install-docker" in cmd or "anet-install-docker" in cmd:
            return 0, "Docker version x\nDocker Compose version y\nINSTALL_OK\n", ""
        if "systemctl stop" in cmd:
            return 0, "", ""
        if "mkdir -p" in cmd and "backup" in cmd or ".anet-migrate-backup" in cmd:
            return 0, "", ""
        if "docker compose" in cmd and "up" in cmd:
            return 0, "", ""
        return 0, "", ""

    monkeypatch.setattr("anet_switcher.migrate_to_docker.run_remote_command", fake_run)
    monkeypatch.setattr("anet_switcher.migrate_to_docker.host_server_runtime", lambda cfg, h: "systemd")
    monkeypatch.setattr(
        "anet_switcher.migrate_to_docker.sftp_put_file",
        lambda *a, **k: None,
    )
    monkeypatch.setattr(
        "anet_switcher.migrate_to_docker.set_host_runtime",
        lambda cfg, h, rt: {"ok": True},
    )

    out = migrate_one_host(base_cfg, "10.0.0.1", dry_run=False, install_docker=True)
    assert out["ok"] is True, out
    steps = [s["step"] for s in out.get("steps") or []]
    assert "install_docker" in steps
    assert "probe_after_install" in steps
    assert "compose_up" in steps
