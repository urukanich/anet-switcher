"""O.2: apply-client сохраняет/дописывает LAN exclude_route_for."""

from __future__ import annotations

from anet_switcher import server_config_db as db
from anet_switcher.server_configure import apply_client_template

_CLIENT_TMPL = """
[main]
address = "10.0.0.1:8443"
tun_name = "anet-client"
exclude_route_for = []

[[servers]]
name = "n1"
dsn = "quic://10.0.0.1:8443"
timeout_secs = 10

[keys]
private_key = "aaa"
server_pub_key = "bbb"
"""


def test_apply_client_merges_lan_exclude(base_cfg, tmp_path, monkeypatch):
    cfg = dict(base_cfg)
    cfg["anet_server_config_db"] = str(tmp_path / "cfg.sqlite")
    cfg["client_toml_path"] = str(tmp_path / "client.toml")
    cfg["double_vpn_endpoint"] = "192.168.1.188:64229"
    cfg["docker_lan_cidrs"] = ""
    # Уже был LAN exclude — должен сохраниться вместе с hint /24.
    (tmp_path / "client.toml").write_text(
        '[main]\nexclude_route_for = ["10.10.0.0/16"]\n',
        encoding="utf-8",
    )
    db.upsert_client_template(cfg, "home", _CLIENT_TMPL)

    out = apply_client_template(cfg, "home", dry_run=True, restart=False)
    assert out["ok"] is True
    excludes = out["lan_excludes"]["exclude_route_for"]
    assert "192.168.1.0/24" in excludes
    assert "10.10.0.0/16" in excludes
    assert "192.168.1.0/24" in out["rendered_preview"]
