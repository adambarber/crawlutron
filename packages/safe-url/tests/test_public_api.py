"""Public API contract for the safe_url package (issue #998 scope)."""

from __future__ import annotations

import logging

import pytest

import safe_url
from safe_url import (
    AddressClass,
    HostPolicy,
    NormalizedUrl,
    admit_or_none,
    admit_with_reason,
    classify,
    host_egress_reason,
    host_policy_reason,
    is_loopback_bind,
    is_public_suffix,
    is_secret_name,
    redact_url,
    redact_urls_in_text,
    registrable_domain,
    scope_allows,
)
from safe_url.host_policy import (
    allow_private_targets,
    default_egress_context,
    reset_private_target_memo,
)
from scripts.walk_primitives import discovered_files
from tests._host_assert import host_in, host_of
from tests._manifest_contract import safe_url_dependencies
from tests.chokepoint_paths import REPO_ROOT

UNRESTRICTED = HostPolicy.unrestricted()
STRICT = HostPolicy.from_strings("example.com", "")


@pytest.fixture(autouse=True)
def _reset_private_target_state(monkeypatch):
    monkeypatch.setenv(default_egress_context().private_target_env, "0")
    reset_private_target_memo()


def test_normalized_url_canonicalizes_case_and_tracking_params():
    url = NormalizedUrl("HTTPS://Example.COM:443/a/b/?utm_source=x#frag", policy=UNRESTRICTED)
    assert url.raw == "https://example.com/a/b/"
    assert url.host == "example.com"
    assert url.site == "example.com"


def test_normalized_url_refuses_private_targets():
    with pytest.raises(ValueError, match="private"):
        NormalizedUrl("http://127.0.0.1/x", policy=UNRESTRICTED)


def test_admit_or_none_refuses_private_targets():
    assert admit_or_none("http://127.0.0.1/x", policy=UNRESTRICTED) is None
    assert admit_or_none(None, policy=UNRESTRICTED) is None
    assert admit_or_none("", policy=UNRESTRICTED) is None


def test_admit_with_reason_surfaces_refusal():
    url, reason = admit_with_reason("http://127.0.0.1/x", policy=UNRESTRICTED)
    assert url is None
    assert reason == "private_network_target"


def test_host_policy_from_strings_parses():
    policy = HostPolicy.from_strings("example.com,*.trusted.example", "*.ads.example")
    assert host_in(policy.allowed_hosts, "example.com")
    assert "trusted.example" in policy.allowed_hosts
    assert "ads.example" in policy.denied_hosts


def test_host_policy_reason_denies_blocked_host():
    policy = HostPolicy.from_strings("", "evil.test")
    assert host_policy_reason("evil.test", policy=policy) == "host_denied"


def test_host_policy_reason_allows_listed_host():
    policy = HostPolicy.from_strings("example.com", "")
    assert host_policy_reason("example.com", policy=policy) is None


def test_host_egress_reason_blocks_private():
    assert host_egress_reason("127.0.0.1") == "private_network_target"
    assert host_egress_reason("8.8.8.8") is None


def test_garbage_private_target_env_warns_and_falls_back(monkeypatch, caplog):
    """An invalid private-target env warns and falls back to secure."""
    monkeypatch.setenv(default_egress_context().private_target_env, "2")
    reset_private_target_memo()
    caplog.set_level(logging.WARNING, logger="safe_url.host_policy")
    assert allow_private_targets() is False
    assert any(
        f"invalid_bool_env for {default_egress_context().private_target_env}" in r.getMessage()
        for r in caplog.records
    )


def test_address_classification_precedence():
    assert classify("127.0.0.1") is AddressClass.LOOPBACK
    assert classify("10.0.0.1") is AddressClass.PRIVATE
    assert classify("8.8.8.8") is AddressClass.PUBLIC
    assert classify("example.com") is AddressClass.NOT_AN_ADDRESS


def test_is_loopback_bind():
    assert is_loopback_bind("127.0.0.1") is True
    assert is_loopback_bind("localhost") is True
    assert is_loopback_bind("10.0.0.1") is False


def test_registrable_domain_and_public_suffix():
    assert registrable_domain("a.b.c.example.com") == "example.com"
    assert registrable_domain("1.2.3.4") == "1.2.3.4"
    assert registrable_domain("a.b.example.co.uk") == "example.co.uk"
    # github.io is a public suffix, so hosts directly under it are their own
    # registrable domain -- the PSL answers site grouping, no heuristic.
    assert registrable_domain("a.github.io") == "a.github.io"
    assert registrable_domain("a.b.github.io") == "b.github.io"
    assert registrable_domain("foo.co.uk") == "foo.co.uk"
    assert is_public_suffix("com") is True
    assert is_public_suffix("github.io") is True
    assert is_public_suffix("example.com") is False


def test_idna_host_punycode():
    from safe_url.host_canonical import idna_host

    assert idna_host("Example.COM") == "example.com"
    assert idna_host("bücher.example") == "xn--bcher-kva.example"


def test_redact_url_masks_credentials():
    assert "pass" not in redact_url("https://user:pass@example.com/hook")
    assert "secret" not in redact_url("https://example.com/hook?key=secret")
    assert host_of(redact_url("https://example.com/hook")) == "example.com"


def test_normalized_url_repr_redacts_the_secret():
    """repr is the redacted form; str stays the true value (explicit access only)."""
    url = NormalizedUrl("https://example.com/hook?token=secret123", policy=UNRESTRICTED)
    assert "secret123" in str(url)
    assert "secret123" not in repr(url)
    assert "[REDACTED]" in repr(url)


def test_redact_urls_in_text_masks_urls():
    text = "failed https://example.com/hook?token=abc now"
    assert "abc" not in redact_urls_in_text(text)
    assert "failed" in redact_urls_in_text(text)


def test_is_secret_name_vocabulary():
    assert is_secret_name("api_key") is True
    assert is_secret_name("token") is True
    assert is_secret_name("design") is False


def test_scope_allows_matches_typed_components():
    from safe_url.host_policy import HostPolicy
    from safe_url.normalized_url import NormalizedUrl

    scope = NormalizedUrl("https://example.com/", policy=HostPolicy.unrestricted())
    keep = NormalizedUrl("https://example.com/keep/page", policy=HostPolicy.unrestricted())
    drop = NormalizedUrl("https://example.com/drop/page", policy=HostPolicy.unrestricted())
    sibling = NormalizedUrl("https://example.com.attacker.io/", policy=HostPolicy.unrestricted())
    anywhere = NormalizedUrl("https://anywhere.example/", policy=HostPolicy.unrestricted())

    assert scope_allows(scope, keep) is True
    assert scope_allows(scope, drop) is True
    assert scope_allows(scope, sibling) is False
    assert scope_allows(None, anywhere) is True


def test_readme_public_surface_count_and_redaction_semantics_match_live_all():
    """Doc-sync: README count and exact redaction examples match live outputs."""
    readme_path = REPO_ROOT / "packages" / "safe-url" / "README.md"
    texts = discovered_files(REPO_ROOT / "packages" / "safe-url", "README.md", include_content=True)
    assert readme_path in texts
    normalized = " ".join(texts[readme_path].split())
    expected = f"`safe_url.__all__` ({len(safe_url.__all__)} names:"
    assert expected in normalized
    for phrase in ("bounded decode closure", "secret_query_parameter", "<unparseable-url>"):
        assert phrase in normalized
    rows = (
        (
            'redact_url("https://x.test/p?token=abc&a=1")',
            "https://x.test/p?token=[REDACTED]&a=1",
            redact_url("https://x.test/p?token=abc&a=1"),
        ),
        (
            'redact_url("https://host;token=abc")',
            "https://host;token=[REDACTED]",
            redact_url("https://host;token=abc"),
        ),
        (
            'redact_url("https://host;token%3Dabc")',
            "https://[REDACTED]",
            redact_url("https://host;token%3Dabc"),
        ),
        (
            'redact_url("//[::1?token=abc")',
            "//[::1?token=[REDACTED]",
            redact_url("//[::1?token=abc"),
        ),
        (
            'redact_url("not a url at all")',
            "<unparseable-url>",
            redact_url("not a url at all"),
        ),
        (
            'redact_url("https://x.test/p#frag")',
            "https://x.test/p",
            redact_url("https://x.test/p#frag"),
        ),
        (
            'redact_url("https://x.test/p#frag", keep_fragment=True)',
            "https://x.test/p#frag",
            redact_url("https://x.test/p#frag", keep_fragment=True),
        ),
    )
    for call, documented, actual in rows:
        assert actual == documented
        assert f"{call} # {documented!r}" in normalized


def test_manifest_declares_regex_and_psl_as_hard_dependencies():
    """regex and publicsuffixlist are hard dependencies, not optional extras."""
    deps = safe_url_dependencies()
    for name in ("regex", "publicsuffixlist"):
        assert any(dep.startswith(f"{name}==") for dep in deps), f"{name} is not a hard-pinned dependency"
