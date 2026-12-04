"""The ``ssrf_guard_required`` fixture must reach every module binding of the resolver.

A ``from ... import resolve_and_pin_host`` copies the function into the importer's namespace,
so patching the definition site alone leaves the production egress door calling the real one.
"""

import sys
import types

import pytest

import crawlutron.transport.pinned_dns as pinned_mod
from crawlutron.transport import egress_proxy
from tests._assertions import host_resolves_to
from tests._policy_factories import UNRESTRICTED_HOST_POLICY, canonical
from tests.fixtures.ssrf_guard_required import recorded_resolver_calls

_PUBLIC_IP = "93.184.216.34"
_PRISTINE_RESOLVER = pinned_mod.resolve_and_pin_host


def test_a_call_through_the_egress_door_is_recorded(ssrf_guard_required, monkeypatch):
    """The egress door owns its own binding; patching pinned_dns alone misses that one."""
    assert egress_proxy.resolve_and_pin_host is not _PRISTINE_RESOLVER, (
        "the egress door still holds the real resolver, so a test can request this fixture "
        "and reach production egress unrecorded"
    )
    with host_resolves_to(monkeypatch, _PUBLIC_IP):
        target = egress_proxy.admit_proxy_target("example.com", policy=UNRESTRICTED_HOST_POLICY)
    assert target.pinned_ip == _PUBLIC_IP
    assert ssrf_guard_required == ["resolve_and_pin_host"]


def test_a_call_through_pinned_dns_directly_is_recorded(ssrf_guard_required, monkeypatch):
    """The control row: the binding the fixture always patched still records its call."""
    with host_resolves_to(monkeypatch, _PUBLIC_IP):
        hostname, pinned = pinned_mod.resolve_and_pin_host(canonical("http://example.com/"))
    assert (hostname, pinned) == ("example.com", _PUBLIC_IP)
    assert ssrf_guard_required == ["resolve_and_pin_host"]


def test_the_witness_reds_when_nothing_reached_the_resolver(monkeypatch):
    """A test that never calls the resolver cannot prove an opt-out, so exit fails."""
    with pytest.raises(pytest.fail.Exception, match="ssrf_guard_required"):
        with recorded_resolver_calls(monkeypatch) as called:
            assert called == []


def test_a_third_module_binding_is_patched_without_being_listed(monkeypatch):
    """The use sites are derived from the importers, so an unlisted importer is covered."""
    third = types.ModuleType("crawlutron_third_binding_probe")
    vars(third)["resolve_and_pin_host"] = _PRISTINE_RESOLVER
    monkeypatch.setitem(sys.modules, third.__name__, third)

    with recorded_resolver_calls(monkeypatch) as called:
        assert vars(third)["resolve_and_pin_host"] is not _PRISTINE_RESOLVER, (
            "the fixture listed resolver modules instead of deriving them from the importers"
        )
        with host_resolves_to(monkeypatch, _PUBLIC_IP):
            vars(third)["resolve_and_pin_host"](canonical("http://example.com/"))
    assert called == ["resolve_and_pin_host"]
