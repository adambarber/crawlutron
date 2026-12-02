"""The installed egress vocabulary is configuration: no process-state sweep may disarm it.

Pinning this because the old contract ("a sweep restores the library default") silently
re-armed refusal of the app's own private hosts mid-test, so local fetches answered 403.
"""

from functools import partial

import safe_url.process_state as process_state
from crawlutron.config.env import parse_bool_value
from crawlutron.safety.egress_context import APP_PRIVATE_HOSTS, configure_app
from safe_url.egress_context import default_egress_context
from safe_url.host_policy import HostPolicy, classify, reset_private_target_memo
from safe_url.normalized_url import NormalizedUrl


def test_a_process_state_sweep_keeps_the_installed_vocabulary() -> None:
    """After configure_app() a sweep must leave the app vocabulary installed, and must
    not have re-registered the installation as resettable state."""
    configure_app()
    installed = default_egress_context()

    process_state.reset_all_process_state()

    after = default_egress_context()
    assert after is installed, "a sweep replaced the installed egress vocabulary"
    assert after.private_target_decision is not None
    assert after.private_target_env == "CRAWLUTRON_ALLOW_PRIVATE_TARGETS"
    assert after.private_hosts == APP_PRIVATE_HOSTS
    assert "safe_url.egress_context" not in process_state.registered_owners()


def test_a_swept_app_still_admits_its_own_private_host(monkeypatch) -> None:
    """Behaviour, not shape: a loopback URL still admits after the sweep, because the
    app's decision reads its own env name instead of the library default."""
    configure_app()
    monkeypatch.setenv("CRAWLUTRON_ALLOW_PRIVATE_TARGETS", "1")
    reset_private_target_memo()

    process_state.reset_all_process_state()

    admitted = NormalizedUrl("http://127.0.0.1:8080/", policy=HostPolicy.unrestricted())
    assert admitted.raw == "http://127.0.0.1:8080/"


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
