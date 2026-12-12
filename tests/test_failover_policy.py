from anet_switcher.checker import (
    next_server_round_robin,
    pick_failover_target,
    server_matching_egress,
)
from anet_switcher.events import (
    changes_client_endpoint,
    failover_confirm_required,
    need_switch_for_policy,
    normalize_failover_policy,
)


def test_normalize_failover_policy():
    assert normalize_failover_policy(None) == "egress_first"
    assert normalize_failover_policy("SWITCHER_FULL") == "switcher_full"
    assert normalize_failover_policy("nope") == "egress_first"


def test_egress_first_no_switch_when_egress_matches_even_if_handshake_bad():
    assert (
        need_switch_for_policy(
            "egress_first",
            anet_ok=False,
            egress_ok=True,
            egress_matches=True,
        )
        is False
    )


def test_egress_first_switch_when_egress_mismatch():
    assert (
        need_switch_for_policy(
            "egress_first",
            anet_ok=True,
            egress_ok=True,
            egress_matches=False,
        )
        is True
    )


def test_egress_first_egress_down_needs_bad_handshake():
    assert (
        need_switch_for_policy(
            "egress_first",
            anet_ok=True,
            egress_ok=False,
            egress_matches=False,
        )
        is False
    )
    assert (
        need_switch_for_policy(
            "egress_first",
            anet_ok=False,
            egress_ok=False,
            egress_matches=False,
        )
        is True
    )


def test_switcher_full_switches_on_handshake_alone():
    assert (
        need_switch_for_policy(
            "switcher_full",
            anet_ok=False,
            egress_ok=True,
            egress_matches=True,
        )
        is True
    )


def test_client_native_same_criteria_as_egress_first_but_no_endpoint_change():
    assert (
        need_switch_for_policy(
            "client_native",
            anet_ok=False,
            egress_ok=True,
            egress_matches=True,
        )
        is False
    )
    assert changes_client_endpoint("client_native") is False
    assert changes_client_endpoint("egress_first") is True


def test_failover_confirm_required_mismatch_and_joint_fail():
    assert failover_confirm_required(anet_ok=True, egress_ok=True, egress_matches=False) is True
    assert failover_confirm_required(anet_ok=False, egress_ok=False, egress_matches=False) is True
    # handshake down, but egress matches — не confirm (для switcher_full switch сразу)
    assert failover_confirm_required(anet_ok=False, egress_ok=True, egress_matches=True) is False
    assert failover_confirm_required(anet_ok=True, egress_ok=True, egress_matches=True) is False
    # egress down, handshake ok — need_switch false for egress_first; confirm тоже false
    assert failover_confirm_required(anet_ok=True, egress_ok=False, egress_matches=False) is False


def test_server_matching_egress_by_ip():
    servers = [
        "62.60.237.81:8443",
        "113.30.152.217:8443",
        "89.185.81.235:8443",
    ]
    assert server_matching_egress(servers, "113.30.152.217") == "113.30.152.217:8443"
    assert server_matching_egress(servers, "10.0.0.1") is None
    assert server_matching_egress(servers, None) is None
    assert server_matching_egress([], "113.30.152.217") is None


def test_pick_failover_align_egress_over_round_robin():
    servers = [
        "62.60.237.81:8443",
        "113.30.152.217:8443",
        "89.185.81.235:8443",
    ]
    # current = first; RR would go to second; egress is third → align to third
    target, how = pick_failover_target(servers, "62.60.237.81:8443", "89.185.81.235")
    assert how == "align_egress"
    assert target == "89.185.81.235:8443"


def test_pick_failover_round_robin_when_egress_not_in_pool():
    servers = [
        "62.60.237.81:8443",
        "113.30.152.217:8443",
        "89.185.81.235:8443",
    ]
    target, how = pick_failover_target(servers, "62.60.237.81:8443", "1.2.3.4")
    assert how == "round_robin"
    assert target == next_server_round_robin(servers, "62.60.237.81:8443")
    assert target == "113.30.152.217:8443"


def test_pick_failover_no_align_when_egress_is_current():
    servers = ["62.60.237.81:8443", "113.30.152.217:8443"]
    target, how = pick_failover_target(servers, "62.60.237.81:8443", "62.60.237.81")
    assert how == "round_robin"
    assert target == "113.30.152.217:8443"
