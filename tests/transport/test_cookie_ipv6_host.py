"""A cookie for an IPv4-mapped IPv6 host never broadens to a dotted suffix (#2404)."""

from __future__ import annotations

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
