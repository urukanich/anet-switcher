"""Регрессии по кодревью: migrate checks, audit sanitize, webhooks, pid, rate-limit XFF."""

from anet_switcher.checker import _pid_looks_like_client
from anet_switcher.events import _webhook_url_blocked
from anet_switcher.migrate_to_docker import migrate_one_host
from anet_switcher.rate_limit import _client_key
from anet_switcher.server_configure import _sanitize_audit_results


def test_pid_refuses_pid1(tmp_path):
    assert _pid_looks_like_client(1, tmp_path / "anet-client") is False
    assert _pid_looks_like_client(0, tmp_path / "anet-client") is False


def test_webhook_blocks_metadata_allows_lan():
    assert _webhook_url_blocked("http://169.254.169.254/latest/meta-data/") is not None
    assert _webhook_url_blocked("http://127.0.0.1:9000/hook") is None
    assert _webhook_url_blocked("http://10.0.0.5:8080/hooks/anet") is None


def test_sanitize_audit_strips_preview():
    rows = _sanitize_audit_results(
        [{"host": "h", "ok": True, "rendered_preview": "BEGIN PRIVATE KEY\nSECRET", "rendered_bytes": 12}]
    )
    assert rows[0]["rendered_preview_omitted"] is True
    assert "rendered_preview" not in rows[0]


def test_migrate_stop_failure_aborts(monkeypatch, base_cfg):
    base_cfg["servers"] = ["10.0.0.1:8443"]
    calls = {"n": 0}

    def fake_run(host, port, user, key, cmd, timeout):
        calls["n"] += 1
        if "DOCKER=" in cmd or "test -f" in cmd:
            return 0, "DOCKER=1\nCOMPOSE=1\nBIN=1\nTOML=1\n", ""
        if "systemctl stop" in cmd:
            return 1, "", "unit busy"
        return 0, "", ""

    monkeypatch.setattr("anet_switcher.migrate_to_docker.run_remote_command", fake_run)
    monkeypatch.setattr("anet_switcher.migrate_to_docker.host_server_runtime", lambda cfg, h: "systemd")
    out = migrate_one_host(base_cfg, "10.0.0.1", dry_run=False)
    assert out["ok"] is False
    assert any(s.get("step") == "stop_systemd" and s.get("ok") is False for s in out.get("steps") or [])
    assert "compose_up" not in [s.get("step") for s in out.get("steps") or []]


def test_rate_limit_ignores_xff_by_default():
    class R:
        headers = {"x-forwarded-for": "1.2.3.4"}
        client = type("C", (), {"host": "10.0.0.9"})()

    # без by_token — чистый IP; XFF только при trust
    assert _client_key(R(), {"api_trust_x_forwarded_for": False, "api_post_rate_limit_by_token": False}) == "10.0.0.9"
    assert _client_key(R(), {"api_trust_x_forwarded_for": True, "api_post_rate_limit_by_token": False}) == "1.2.3.4"
    # с by_token — суффикс actor (anon без request.state)
    assert _client_key(R(), {"api_trust_x_forwarded_for": False}).startswith("10.0.0.9|")
