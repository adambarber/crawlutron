"""The private-target hatch is operator-scoped: an exposed bind must refuse to start."""

from __future__ import annotations

import pytest

from crawlutron_rest.bind_posture import refuse_private_targets_on_exposed_bind
from safe_url.host_policy import (
    allow_private_targets,
    default_egress_context,
    host_egress_reason,
    reset_private_target_memo,
)

_ENV = default_egress_context().private_target_env


@pytest.fixture
def hatch(monkeypatch):
    monkeypatch.setenv(_ENV, "1")
    reset_private_target_memo()
    yield
    reset_private_target_memo()


@pytest.fixture
def no_hatch(monkeypatch):
    monkeypatch.setenv(_ENV, "0")
    reset_private_target_memo()
    yield
    reset_private_target_memo()


@pytest.mark.parametrize("host", ["0.0.0.0", "10.0.0.1", "::", ""])
@pytest.mark.usefixtures("hatch")
def test_an_exposed_bind_refuses_the_hatch(host: str):
    """The hatch is process-global; on a reachable bind every anonymous caller inherits it."""
    with pytest.raises(RuntimeError, match="private-target"):
        refuse_private_targets_on_exposed_bind(host)


@pytest.mark.parametrize("host", ["127.0.0.1", "localhost", "::1"])
@pytest.mark.usefixtures("hatch")
def test_a_loopback_bind_keeps_the_operator_hatch(host: str):
    """Loopback is operator-owned: the hatch stays usable and really admits private targets."""
    refuse_private_targets_on_exposed_bind(host)
    assert allow_private_targets() is True
    assert host_egress_reason("127.0.0.1") is None


@pytest.mark.parametrize("host", ["0.0.0.0", "10.0.0.1"])
@pytest.mark.usefixtures("no_hatch")
def test_an_exposed_bind_without_the_hatch_starts(host: str):
    """Exposure is only refused together with the hatch; a public bind with it off is fine."""
    refuse_private_targets_on_exposed_bind(host)
    assert host_egress_reason("127.0.0.1") == "private_network_target"
