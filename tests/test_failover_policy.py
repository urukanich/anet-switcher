# -*- coding: utf-8 -*-
from events import changes_client_endpoint, need_switch_for_policy, normalize_failover_policy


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
