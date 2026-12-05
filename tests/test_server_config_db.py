"""CRUD SQLite config DB."""

from __future__ import annotations


def test_templates_bindings_groups_runtime_audit(base_cfg, tmp_path):
    from anet_switcher import server_config_db as db

    path = tmp_path / "cfg.sqlite"
    cfg = {**base_cfg, "anet_server_config_db": str(path)}

    t = db.upsert_template(cfg, "srv-a", '[server]\nquic_bind_to = "0.0.0.0:8443"\n')
    assert t["name"] == "srv-a"
    assert t["id"] > 0
    t2 = db.upsert_template(cfg, "srv-a", '[server]\nquic_bind_to = "0.0.0.0:9443"\n')
    assert t2["id"] == t["id"]

    listed = db.list_templates(cfg)
    assert any(x["name"] == "srv-a" for x in listed)
    got = db.get_template(cfg, "srv-a")
    assert got and "9443" in got["body"]

    ct = db.upsert_client_template(cfg, "cli", '[main]\naddress = "1.2.3.4:1"\n')
    assert ct["kind"] == "client"
    assert db.get_client_template(cfg, "cli")["name"] == "cli"
    assert any(x["name"] == "cli" for x in db.list_client_templates(cfg))

    db.upsert_binding(cfg, "10.0.0.1", "srv-a", '{"anet_listen":"0.0.0.0:8443"}')
    b = db.get_binding(cfg, "10.0.0.1")
    assert b and b["template_name"] == "srv-a"
    assert len(db.list_bindings(cfg)) == 1

    g = db.create_host_group(cfg, "edge")
    assert g["name"] == "edge"
    put = db.replace_host_group_members(cfg, "edge", ["10.0.0.1", "10.0.0.2"], allowed_hosts={"10.0.0.1", "10.0.0.2"})
    assert put["ok"] and put["count"] == 2
    groups = db.list_host_groups(cfg)
    assert any(g.get("member_count") == 2 for g in groups)

    rt = db.set_host_runtime(cfg, "10.0.0.1", "docker")
    assert rt.get("ok") is True
    assert db.get_host_runtime(cfg, "10.0.0.1") == "docker"

    db.append_audit_log(cfg, "configure", True, {"dry_run": True})
    audit = db.list_audit_log(cfg, limit=10)
    assert audit["ok"] and audit["entries"][0]["kind"] == "configure"

    ok, err = db.delete_template(cfg, "srv-a")
    assert ok is False  # binding exists
    assert err

    db.delete_binding(cfg, "10.0.0.1")
    ok2, _ = db.delete_template(cfg, "srv-a")
    assert ok2 is True
    ok3, _ = db.delete_client_template(cfg, "cli")
    assert ok3 is True
    ok4, _ = db.delete_host_group(cfg, "edge")
    assert ok4 is True
