from anet_switcher.checker import (
    client_service_action,
    get_egress_ip,
    normalize_client_runtime,
    process_client_action,
    restart_anet_client,
)


def test_normalize_client_runtime():
    assert normalize_client_runtime(None) == "systemd"
    assert normalize_client_runtime("PROCESS") == "process"
    assert normalize_client_runtime("weird") == "systemd"


def test_process_start_stop_restart(tmp_path, base_cfg, monkeypatch):
    """Без реального sleep: мок Popen/kill, проверяем ветку process."""
    bin_path = tmp_path / "anet-client"
    bin_path.write_text("#!/bin/sh\necho hi\n", encoding="utf-8")
    bin_path.chmod(0o755)
    base_cfg["client_runtime"] = "process"
    base_cfg["anet_client_install_dir"] = str(tmp_path)
    base_cfg["anet_client_binary_name"] = "anet-client"
    pid_file = tmp_path / "c.pid"
    base_cfg["anet_client_pid_file"] = str(pid_file)
    base_cfg["client_toml_path"] = str(tmp_path / "client.toml")
    (tmp_path / "client.toml").write_text('[main]\naddress = "1.1.1.1:1"\n', encoding="utf-8")

    class FakeProc:
        pid = 4242

        def poll(self):
            return None

    monkeypatch.setattr("anet_switcher.checker.subprocess.Popen", lambda *a, **k: FakeProc())
    monkeypatch.setattr("anet_switcher.checker._pid_looks_like_client", lambda pid, binary: pid > 1)
    monkeypatch.setattr("anet_switcher.checker._matching_client_pids", lambda binary: [])
    monkeypatch.setattr("anet_switcher.checker._install_sigchld_reaper", lambda: None)
    monkeypatch.setattr("anet_switcher.checker._reap_pid", lambda pid: None)
    monkeypatch.setattr("anet_switcher.checker._pid_is_zombie", lambda pid: False)
    alive = {"4242": True}

    def fake_kill(pid, sig=0):
        import signal as sigmod

        if not alive.get(str(pid)):
            raise OSError("no process")
        if sig in (sigmod.SIGTERM, sigmod.SIGKILL):
            alive[str(pid)] = False

    monkeypatch.setattr("anet_switcher.checker.os.kill", fake_kill)

    ok, msg = process_client_action(base_cfg, "start")
    assert ok, msg
    assert pid_file.read_text().strip() == "4242"

    # restart: stop clears pid, start writes again
    alive["4242"] = True
    ok, msg = process_client_action(base_cfg, "restart")
    assert ok, msg

    alive["4242"] = True
    pid_file.write_text("4242\n", encoding="utf-8")
    ok, msg = process_client_action(base_cfg, "stop")
    assert ok, msg
    assert not pid_file.exists()


def test_get_egress_ip_via_iface_missing(monkeypatch):
    class FakePath:
        def __init__(self, p):
            self.p = str(p)

        def is_dir(self):
            return self.p == "/sys/class/net"

        def exists(self):
            return False

    monkeypatch.setattr("anet_switcher.checker.Path", FakePath)
    ok, msg = get_egress_ip("https://api.ipify.org", via_iface="anet-client")
    assert ok is False
    assert "anet-client" in msg


def test_get_egress_ip_via_iface_uses_bind(monkeypatch):
    class FakePath:
        def __init__(self, p):
            self.p = str(p)

        def is_dir(self):
            return self.p == "/sys/class/net"

        def exists(self):
            return self.p == "/sys/class/net/anet-client"

    monkeypatch.setattr("anet_switcher.checker.Path", FakePath)
    monkeypatch.setattr(
        "anet_switcher.checker._resolve_hostname_prefer_ipv4",
        lambda h: "198.51.100.7",
    )
    monkeypatch.setattr(
        "anet_switcher.checker._http_get_text_via_iface",
        lambda *a, **k: "203.0.113.9",
    )
    # main route via eth0 — раньше это был hard-fail; теперь bind path
    monkeypatch.setattr("anet_switcher.checker.route_output_dev", lambda dest="1.1.1.1": "eth0")
    ok, ip = get_egress_ip("https://api.ipify.org", via_iface="anet-client")
    assert ok is True
    assert ip == "203.0.113.9"


def test_pid_alive_false_for_zombie(monkeypatch):
    import anet_switcher.checker as ch

    monkeypatch.setattr(ch, "_pid_is_zombie", lambda pid: pid == 9)
    reaped = []
    monkeypatch.setattr(ch, "_reap_pid", lambda pid: reaped.append(pid))
    assert ch._pid_alive(9) is False
    assert reaped == [9]


def test_client_service_action_routes_to_systemd(monkeypatch, base_cfg):
    called = {}

    def fake_systemctl(svc, action, timeout_sec=60.0):
        called["svc"] = svc
        called["action"] = action
        return True, "ok"

    monkeypatch.setattr("anet_switcher.checker.systemctl_action", fake_systemctl)
    base_cfg["client_runtime"] = "systemd"
    base_cfg["anet_service_name"] = "anet-client"
    ok, msg = client_service_action(base_cfg, "restart", timeout_sec=5)
    assert ok and called["action"] == "restart" and called["svc"] == "anet-client"


def test_restart_anet_client_accepts_cfg(monkeypatch, base_cfg):
    called = []
    heals: list[str] = []

    def fake_csa(cfg, action, timeout_sec=60.0):
        called.append((action, timeout_sec))
        return True, "ok"

    monkeypatch.setattr("anet_switcher.checker.client_service_action", fake_csa)
    monkeypatch.setattr(
        "anet_switcher.docker_lan.maybe_reapply_docker_lan_routes",
        lambda cfg: heals.append("lan") or {"ok": True, "skipped": True},
    )
    monkeypatch.setattr(
        "anet_switcher.double_vpn.routing.maybe_reapply_wg_endpoint_routing",
        lambda cfg: heals.append("fwmark") or {"ok": True, "skipped": True},
    )
    monkeypatch.setattr(
        "anet_switcher.double_vpn.routing.maybe_reapply_host_on_wan",
        lambda cfg: heals.append("how") or {"ok": True, "skipped": True},
    )
    monkeypatch.setattr("time.sleep", lambda _s: None)
    ok, _ = restart_anet_client(base_cfg)
    assert ok and called[0][0] == "restart"
    assert heals.count("fwmark") >= 1
    assert heals.count("lan") >= 1
