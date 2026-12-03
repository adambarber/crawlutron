"""Slash-bounded typed scope matching for scope_allows."""

from __future__ import annotations

from safe_url.host_policy import HostPolicy
from safe_url.normalized_url import NormalizedUrl
from safe_url.scope_match import scope_allows

UNRESTRICTED = HostPolicy.unrestricted()


def _url(raw: str) -> NormalizedUrl:
    return NormalizedUrl(raw, policy=UNRESTRICTED)


def test_scope_allows_refuses_unbounded_path_prefix():
    """A path prefix must not admit a sibling segment: /docs vs /docs-malicious."""
    scope = _url("https://example.com/docs")
    assert scope_allows(scope, _url("https://example.com/docs-malicious")) is False
    assert scope_allows(scope, _url("https://example.com/docsother")) is False


def test_scope_allows_admits_exact_and_child_paths():
    scope = _url("https://example.com/docs")
    assert scope_allows(scope, _url("https://example.com/docs")) is True
    assert scope_allows(scope, _url("https://example.com/docs/")) is True
    assert scope_allows(scope, _url("https://example.com/docs/x")) is True
    assert scope_allows(scope, _url("https://example.com/docs/x/y")) is True


def test_scope_allows_trailing_slash_scope_admits_children():
    scope = _url("https://example.com/keep/")
    assert scope_allows(scope, _url("https://example.com/keep/")) is True
    assert scope_allows(scope, _url("https://example.com/keep/x")) is True


def test_scope_allows_root_scope_admits_whole_site():
    scope = _url("https://example.com/")
    assert scope_allows(scope, _url("https://example.com/anything")) is True
    assert scope_allows(scope, _url("https://example.com/deep/path")) is True


def test_scope_allows_trailing_slash_scope_refuses_sibling_prefix():
    # /docs/ admits /docs/x but not /docs itself nor /docsx (slash-bounded).
    scope = _url("https://example.com/docs/")
    assert scope_allows(scope, _url("https://example.com/docs")) is False
    assert scope_allows(scope, _url("https://example.com/docsx")) is False
    assert scope_allows(scope, _url("https://example.com/docs/x")) is True


def test_scope_allows_bare_host_scope_admits_whole_site():
    # A scope with no path (https://example.com, path == "") admits the whole site.
    scope = _url("https://example.com")
    assert scope_allows(scope, _url("https://example.com/anything")) is True
    assert scope_allows(scope, _url("https://example.com/deep/path")) is True


def test_scope_allows_refuses_sibling_host():
    scope = _url("https://example.com/")
    assert scope_allows(scope, _url("https://example.com.attacker.io/")) is False


def test_scope_allows_admits_same_site_subdomain():
    """site is the registrable domain: blog.example.com shares example.com's site."""
    scope = _url("https://example.com/")
    assert scope_allows(scope, _url("https://blog.example.com/")) is True


def test_scope_allows_none_admits_everything():
    assert scope_allows(None, _url("https://anywhere.example/")) is True


def test_scope_refuses_dot_segment_paths_that_escape_the_scope():
    """Dot segments must not widen a slash-bounded scope: /docs must not admit
    /docs/../secret or /docs/%2e%2e/secret (both resolve to /secret on the
    origin). Only canonicalizing paths (#1731) keeps the boundary."""
    scope = _url("https://e.com/docs")
    assert scope_allows(scope, _url("https://e.com/docs/../secret")) is False
    assert scope_allows(scope, _url("https://e.com/docs/%2e%2e/secret")) is False
    assert scope_allows(scope, _url("https://e.com/docs-malicious")) is False
    assert scope_allows(scope, _url("https://e.com/docs")) is True
