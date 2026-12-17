"""The installed egress vocabulary is configuration: no process-state sweep may disarm it.

Pinning this because the old contract ("a sweep restores the library default") silently
re-armed refusal of the app's own private hosts mid-test, so local fetches answered 403.
"""

import safe_url.process_state as process_state
from crawlutron.safety.egress_context import APP_PRIVATE_HOSTS, configure_app
from safe_url.egress_context import default_egress_context
from safe_url.host_policy import HostPolicy, reset_private_target_memo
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
