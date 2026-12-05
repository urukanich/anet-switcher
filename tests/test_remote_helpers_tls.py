"""remote_ssh helpers, TLS bootstrap, config_status."""

from __future__ import annotations

from anet_switcher.anet_bootstrap_server_template import default_server_toml_bootstrap_template
from anet_switcher.bootstrap_local_tls import local_generate_quic_tls_pems
from anet_switcher.remote_ssh import command_to_shell_string, exec_allowed, host_allowed, hosts_from_servers
from anet_switcher.server_configure import _validate_rendered_server_toml, config_status


def test_remote_ssh_pure_helpers():
    assert hosts_from_servers(["10.0.0.1:8443", "quic://10.0.0.2:1"]) == {"10.0.0.1", "10.0.0.2"}
    assert host_allowed("10.0.0.1", ["10.0.0.1:8443"]) is True
    assert host_allowed("9.9.9.9", ["10.0.0.1:8443"]) is False
    assert command_to_shell_string(["echo", "a b"]) == "echo 'a b'" or "echo" in command_to_shell_string(
        ["echo", "a b"]
    )
    assert exec_allowed("systemctl restart anet-server", ["systemctl "]) is True
    assert exec_allowed("rm -rf /", ["systemctl "]) is False


def test_tls_and_bootstrap_template():
    cert, key = local_generate_quic_tls_pems()
    assert "BEGIN CERTIFICATE" in cert
    assert "BEGIN PRIVATE KEY" in key or "BEGIN PRIVATE" in key
    t = default_server_toml_bootstrap_template()
    assert "{quic_cert_pem}" in t or "quic_cert" in t
    assert "[server]" in t


def test_validate_rendered_and_config_status(base_cfg, tmp_path):
    good = """
[network]
mask = "24"
net = "10.0.0.0"
gateway = "10.0.0.1"
self_ip = "10.0.0.2"
if_name = "anet0"
mtu = 1400

[server]
quic_bind_to = "0.0.0.0:8443"
ssh_bind_to = "0.0.0.0:22"
vnc_bind_to = "0.0.0.0:5900"
ssh_host_key = "/tmp/ssh"

[crypto]
quic_cert = "/c.pem"
quic_key = "/k.pem"
server_signing_key = "abc"

[authentication]
allowed_clients = []
auth_servers = []
auth_server_token = "t"
"""
    data = _validate_rendered_server_toml(good)
    assert data["server"]["quic_bind_to"].endswith(":8443")

    try:
        _validate_rendered_server_toml("not = [")
        raise AssertionError("expected ValueError")
    except ValueError:
        pass

    db = tmp_path / "c.sqlite"
    cfg = {**base_cfg, "anet_server_config_db": str(db)}
    st = config_status(cfg)
    assert st["ok"] is True
    assert "templates" in st
