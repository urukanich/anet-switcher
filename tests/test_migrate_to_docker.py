from anet_switcher.migrate_to_docker import run_migrate_to_docker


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
        return 0, "DOCKER=1\nBIN=1\nTOML=1\n", ""

    monkeypatch.setattr("anet_switcher.migrate_to_docker.run_remote_command", fake_run)
    monkeypatch.setattr("anet_switcher.migrate_to_docker.host_server_runtime", lambda cfg, h: "systemd")

    out = run_migrate_to_docker(base_cfg, ["10.0.0.1"], dry_run=True)
    assert out["ok"] is True
    assert out["dry_run"] is True
    assert out["results"][0]["ok"] is True
    assert out["results"][0].get("dry_run") is True
    steps = [s["step"] for s in out["results"][0]["steps"]]
    assert "probe" in steps and "plan" in steps
