"""A cookie for an IPv4-mapped IPv6 host never broadens to a dotted suffix (#2404)."""

from __future__ import annotations

import pytest

from crawlutron.transport.cookie_jar import CookieJar
from tests._policy_factories import canonical


def _header_for(jar: CookieJar, url: str) -> str:
    return jar.cookie_header_for(canonical(url))


def test_ipv4_mapped_host_refuses_a_dotted_numeric_domain_cookie():
    """Mutant: restoring dotted-numeric _is_ip_host accepts Domain=3.4 and sends it."""
    jar = CookieJar()
    jar.add_cookie_header(canonical("http://[::ffff:1.2.3.4]/"), "sid=abc; Domain=3.4; Path=/")
    assert _header_for(jar, "http://evil.3.4/") == ""
    assert _header_for(jar, "http://[::ffff:1.2.3.4]/") == ""


def test_ipv4_mapped_host_refuses_a_three_octet_domain_cookie():
    """Mutant: restoring dotted-numeric _is_ip_host lets a 3-octet suffix broad-match."""
    jar = CookieJar()
    jar.add_cookie_header(canonical("http://[::ffff:1.2.3.4]/"), "sid=abc; Domain=2.3.4; Path=/")
    assert _header_for(jar, "http://evil.2.3.4/") == ""


def test_a_plain_domain_host_still_broadens_to_its_suffix():
    """Mutant: rejecting every dotted host would break normal domain suffix matching."""
    jar = CookieJar()
    jar.add_cookie_header(canonical("http://sub.a.example/"), "sid=abc; Domain=a.example")
    assert _header_for(jar, "http://other.a.example/") == "sid=abc"
    assert _header_for(jar, "http://other.example/") == ""


def test_ipv4_mapped_host_without_a_domain_never_leaks_to_a_dotted_suffix():
    """Quiet: a host-only cookie on the mapped literal is not sent to evil.3.4."""
    jar = CookieJar()
    jar.add_cookie_header(canonical("http://[::ffff:1.2.3.4]/"), "sid=abc; Path=/")
    assert _header_for(jar, "http://evil.3.4/") == ""


@pytest.mark.parametrize(
    "host_url",
    ["http://[2001:db8::1.2.3.4]/", "http://[::1.2.3.4]/"],
    ids=["embedded-v4", "compatible-v4"],
)
def test_embedded_ipv4_in_ipv6_refuses_a_dotted_quad_domain_cookie(host_url):
    """Mutant: missing an embedded-IPv4 literal lets Domain=3.4 broad-match."""
    jar = CookieJar()
    jar.add_cookie_header(canonical(host_url), "sid=abc; Domain=3.4; Path=/")
    assert _header_for(jar, "http://evil.3.4/") == ""
    assert _header_for(jar, host_url) == ""


def test_native_ipv6_host_only_cookie_is_never_sent_to_another_host():
    """Native IPv6 literal host keeps its host-only cookie away from other hosts."""
    jar = CookieJar()
    jar.add_cookie_header(canonical("http://[2001:db8::1]/"), "sid=abc; Path=/")
    assert _header_for(jar, "http://example.com/") == ""


def test_native_ipv6_host_refuses_a_domain_qualified_cookie():
    """Mutant: treating a native IPv6 literal as a name would accept a domain cookie."""
    jar = CookieJar()
    jar.add_cookie_header(canonical("http://[2001:db8::1]/"), "sid=abc; Domain=db8::1; Path=/")
    assert _header_for(jar, "http://[2001:db8::1]/") == ""
