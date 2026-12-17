"""Destination-port policy: admission constrains the port, not only the address class."""

from __future__ import annotations

import pytest

from safe_url.host_policy import HostPolicy
from safe_url.normalized_url import NormalizedUrl, admit_with_reason, refusal_literals
from safe_url.port_policy import DEFAULT_DENIED_PORTS, PortPolicy

UNRESTRICTED = HostPolicy.unrestricted()

#: The brief's default deny set: shell, mail, SMB, and the database/cache ports.
DEFAULT_SENSITIVE_PORTS = (21, 22, 23, 24, 25, 445, 1433, 3306, 5432, 6379, 9200, 11211, 27017)


def _policy(*, allowed_ports: str = "", denied_ports: str = "") -> HostPolicy:
    return HostPolicy.from_strings("", "", allowed_ports=allowed_ports, denied_ports=denied_ports)


def test_the_default_deny_set_is_the_sensitive_service_ports():
    assert DEFAULT_DENIED_PORTS == frozenset(DEFAULT_SENSITIVE_PORTS)


@pytest.mark.parametrize("port", DEFAULT_SENSITIVE_PORTS)
def test_a_public_host_on_a_default_denied_port_is_refused(port: int):
    """A public host is still an open relay when the destination port is redis or ssh."""
    with pytest.raises(ValueError) as caught:
        NormalizedUrl(f"https://public.example:{port}/", policy=UNRESTRICTED)
    assert str(caught.value) == "port_denied"


@pytest.mark.parametrize("port", [1, 20, 8080, 8443, 3000, 65534, 65535])
def test_a_non_sensitive_port_still_admits(port: int):
    url = NormalizedUrl(f"https://public.example:{port}/", policy=UNRESTRICTED)
    assert url.raw == f"https://public.example:{port}/"


@pytest.mark.parametrize(("scheme", "port"), [("http", 80), ("https", 443)])
def test_default_ports_are_stripped_as_before(scheme: str, port: int):
    url = NormalizedUrl(f"{scheme}://public.example:{port}/", policy=UNRESTRICTED)
    assert url.raw == f"{scheme}://public.example/"


@pytest.mark.parametrize("port", [0, 65536, -1])
def test_an_out_of_range_port_is_invalid_port_not_a_canonical_identity(port: int):
    with pytest.raises(ValueError) as caught:
        NormalizedUrl(f"https://public.example:{port}/", policy=UNRESTRICTED)
    assert str(caught.value) == "invalid_port"


def test_port_zero_is_named_invalid_port_never_admitted():
    """The ride-along: port 0 used to ride through as a canonical identity."""
    _url, reason = admit_with_reason("https://public.example:0/", policy=UNRESTRICTED)
    assert reason == "invalid_port"


def test_an_operator_allow_list_is_exclusive_except_the_web_ports():
    policy = _policy(allowed_ports="8443")
    assert NormalizedUrl("https://public.example:8443/", policy=policy).raw == "https://public.example:8443/"
    assert NormalizedUrl("https://public.example/", policy=policy).raw == "https://public.example/"
    with pytest.raises(ValueError, match="port_not_allowed"):
        NormalizedUrl("https://public.example:8080/", policy=policy)


def test_an_operator_deny_list_is_additive_to_the_default_deny_set():
    policy = _policy(allowed_ports="8443", denied_ports="8080")
    with pytest.raises(ValueError, match="port_denied"):
        NormalizedUrl("https://public.example:8080/", policy=policy)
    with pytest.raises(ValueError, match="port_denied"):
        NormalizedUrl("https://public.example:6379/", policy=policy)
    assert NormalizedUrl("https://public.example:8443/", policy=policy).raw == "https://public.example:8443/"


def test_an_additive_allow_list_admits_one_default_denied_port_only():
    policy = _policy(allowed_ports="6379")
    assert NormalizedUrl("https://public.example:6379/", policy=policy).raw == "https://public.example:6379/"
    with pytest.raises(ValueError, match="port_denied"):
        NormalizedUrl("https://public.example:3306/", policy=policy)


def test_a_denied_port_beats_the_same_port_allowed():
    policy = _policy(allowed_ports="8443", denied_ports="8443")
    with pytest.raises(ValueError, match="port_denied"):
        NormalizedUrl("https://public.example:8443/", policy=policy)


class _OperatorSettings:
    """The four policy attributes ``HostPolicy.from_settings`` reads."""

    allowed_hosts = ""
    denied_hosts = ""
    allowed_ports = "8443"
    denied_ports = ""


def test_host_policy_from_settings_reads_the_operator_port_lists():
    policy = HostPolicy.from_settings(_OperatorSettings())
    assert policy.ports.allowed == frozenset({80, 443, 8443})
    assert NormalizedUrl("https://public.example:8443/", policy=policy).raw == "https://public.example:8443/"
    with pytest.raises(ValueError, match="port_not_allowed"):
        NormalizedUrl("https://public.example:8080/", policy=policy)


@pytest.mark.parametrize("raw", ["abc", "70000", "-5", "1.5"])
def test_a_garbage_operator_port_list_is_a_named_config_refusal(raw: str):
    with pytest.raises(ValueError, match="invalid_port_config"):
        PortPolicy.from_strings(raw)


def test_link_resolution_refuses_a_denied_port_instead_of_raising():
    """A discovered link is refusable data; it must never poison the page's own parse."""
    source = NormalizedUrl("https://public.example/", policy=UNRESTRICTED)
    assert source.resolve("https://elsewhere.example:6379/") is None


def test_the_reason_door_names_the_port_refusal():
    url, reason = admit_with_reason("https://public.example:6379/", policy=UNRESTRICTED)
    assert url is None
    assert reason == "port_denied"


def test_the_refusal_vocabulary_publishes_port_denied_and_port_not_allowed():
    assert "port_denied" in refusal_literals()
    assert "port_not_allowed" in refusal_literals()


def test_the_reason_door_names_the_allow_list_miss():
    url, reason = admit_with_reason("https://public.example:8080/", policy=_policy(allowed_ports="80,443"))
    assert url is None
    assert reason == "port_not_allowed"


def test_a_port_hidden_in_userinfo_cannot_smuggle_a_denied_destination():
    """`host:6379@other` reads as userinfo, never as an admitted dial to 6379."""
    with pytest.raises(ValueError) as caught:
        NormalizedUrl("https://public.example:6379@other.example/", policy=UNRESTRICTED)
    assert str(caught.value) == "userinfo_refused"


@pytest.mark.parametrize("raw", ["HTTPS://PUBLIC.EXAMPLE:6379/", "https://public.example.:6379/"])
def test_case_and_trailing_dots_cannot_walk_past_the_port_policy(raw: str):
    """Normalization folds the host but never drops the port verdict."""
    with pytest.raises(ValueError) as caught:
        NormalizedUrl(raw, policy=UNRESTRICTED)
    assert str(caught.value) == "port_denied"


@pytest.mark.parametrize(
    ("port", "outcome"),
    [
        (0, "invalid_port"),
        (1, "admit"),
        (20, "admit"),
        (21, "port_denied"),
        (79, "admit"),
        (80, "admit"),
        (443, "admit"),
        (444, "admit"),
        (65535, "admit"),
        (65536, "invalid_port"),
    ],
)
def test_the_port_boundary_matrix(port: int, outcome: str):
    if outcome == "admit":
        assert NormalizedUrl(f"https://public.example:{port}/", policy=UNRESTRICTED).raw
        return
    with pytest.raises(ValueError) as caught:
        NormalizedUrl(f"https://public.example:{port}/", policy=UNRESTRICTED)
    assert str(caught.value) == outcome
