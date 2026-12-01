"""Test that the injected egress context is reset between tests."""

from functools import partial

import safe_url.process_state as process_state
from crawlutron.config.env import parse_bool_value
from crawlutron.safety.egress_context import configure_app
from safe_url.egress_context import default_egress_context
from safe_url.host_policy import HostPolicy, classify, reset_private_target_memo
from safe_url.normalized_url import NormalizedUrl


def test_egress_context_reset_restores_default():
    """After configure_app() installs an injected context, reset_all_process_state()
    must restore the library default EgressContext (no private_target_decision)."""
    # Harness ran reset_all_process_state; simulate post-import state.
    configure_app()

    initial_ctx = default_egress_context()
    assert initial_ctx.private_target_decision is not None

    configure_app()
    after_configure = default_egress_context()
    assert after_configure.private_target_decision is not None
    assert after_configure.private_target_decision is not initial_ctx.private_target_decision

    process_state.reset_all_process_state()

    reset_ctx = default_egress_context()
    assert reset_ctx.private_target_decision is None
    assert reset_ctx.private_hosts == ("localhost",)
    assert reset_ctx.private_target_env == "SAFE_URL_ALLOW_PRIVATE_TARGETS"


def test_ordering_configure_app_then_memoization_test(monkeypatch):
    """A test that calls configure_app() followed by the memoization test logic
    must leave the default context restored (the env parser IS called on the first admit)."""
    configure_app()
    configure_app()
    reset_private_target_memo()

    monkeypatch.setenv("CRAWLUTRON_ALLOW_PRIVATE_TARGETS", "0")
    counts = {"parse": 0, "ip": 0}

    real_parse = parse_bool_value
    real_classify = classify

    def counting_parse(raw, default, *, env_name):
        counts["parse"] += 1
        return real_parse(raw, default, env_name=env_name)

    def counting_classify(host):
        counts["ip"] += 1
        return real_classify(host)

    monkeypatch.setattr("crawlutron.config.env.parse_bool_value", counting_parse)
    monkeypatch.setattr("safe_url.host_policy.classify", counting_classify)

    _HOST_POLICY = HostPolicy.unrestricted()
    admit = partial(NormalizedUrl, policy=_HOST_POLICY)

    URL = "https://MEMO-T2-9E16C.TEST:443/path/?b=2&utm_source=x&a=1#frag"
    first = admit(URL)
    parse_after_first = counts["parse"]
    ip_after_first = counts["ip"]

    assert parse_after_first >= 1, f"Expected parse_after_first >= 1, got {parse_after_first}"
    assert ip_after_first >= 1, f"Expected ip_after_first >= 1, got {ip_after_first}"

    second = admit(URL)
    assert second == first
    assert first.raw == "https://memo-t2-9e16c.test/path/?a=1&b=2"

    assert counts["parse"] == parse_after_first
    assert counts["ip"] == ip_after_first


def test_reset_has_pair_reports_non_default_state():
    """The reset/has pair reports non-default state only when an injected context
    is installed, and the default context is restored by the reset family."""
    from safe_url.egress_context import default_egress_context

    configure_app()

    assert default_egress_context().private_target_decision is not None
    assert process_state.owner_has_state("safe_url.egress_context") is True

    process_state.reset_all_process_state()

    assert default_egress_context().private_target_decision is None
    assert process_state.owner_has_state("safe_url.egress_context") is False

    configure_app()
    assert default_egress_context().private_target_decision is not None
    assert process_state.owner_has_state("safe_url.egress_context") is True

    process_state.reset_all_process_state()
    assert default_egress_context().private_target_decision is None
    assert process_state.owner_has_state("safe_url.egress_context") is False
