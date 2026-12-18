"""A webhook URL whose query carries a secret-named parameter is refused at
admission: it would persist plaintext at rest (watches.webhook_url) and leave
at delivery time; webhook auth is policy.credentials, never URL params.
"""

from urllib.parse import quote, unquote

import pytest

from crawlutron.models.webhook_target import WebhookTarget
from safe_url.host_policy import HostPolicy
from safe_url.normalized_url import NormalizedUrl
from safe_url.secret_name_opinion import SECRET_NAME_ROSTER
from tests._nested_secret_fixtures import (
    INVALID_UTF8_ESCAPES,
    NESTED_SECRET_REFUSALS,
    PUNCTUATION_LEAK_CASES,
    QUIET_QUERIES,
    punctuation_leak_queries,
)


def _expected_refusal(secret: str) -> str:
    """The exact webhook admission refusal text for one secret parameter name."""
    return (
        f"webhook URL query parameter {secret!r} carries credential-shaped vocabulary"
        " and is refused; webhook auth is policy credentials, never URL params"
    )


def _refusal_message(query: str) -> str:
    """The admission refusal message for one raw query, never echoing its value."""
    url = f"https://receiver.example/hook?{query}"
    with pytest.raises(ValueError) as caught:
        WebhookTarget.admit(url, host_policy=HostPolicy.unrestricted())
    return str(caught.value)


def _expected_punctuation_secret(prefix: str, name: str, query: str) -> str:
    """The exact secret parameter name a punctuation-prefixed query reports."""
    if prefix in {"&", ";", "="}:
        return name
    if query.startswith("q=") and prefix in {"?", "%23", "%26", "%3B", "%3D", "%3F"}:
        return name
    decoded = unquote(prefix) if prefix.startswith("%") else prefix
    if prefix == "+":
        decoded = " "
    stem = "x" if query.startswith("x") else "a"
    return f"{stem}{decoded}{name}"


def test_admit_refuses_secret_named_query_parameter():
    assert _refusal_message("token=secret123") == _expected_refusal("token")


@pytest.mark.parametrize(
    "query",
    [
        "%74oken=abc",
        "%2574oken=abc",
        "%252574oken=abc",
        "x%3Ftoken%3Dabc=1",
        "x%3F%2574oken%3Dabc=1",
        "x%3F%252574oken%3Dabc=1",
    ],
)
def test_admit_refuses_encoded_and_name_embedded_secret_parameters(query):
    """Kills mutant: one-decode admission letting double/triple/nested names through."""
    message = _refusal_message(query)
    assert message == _expected_refusal("token")


@pytest.mark.parametrize(
    "query",
    [
        "token",
        "%2574oken",
        "x%3Ftoken%3Dabc",
        "q=%3Ftoken%3Dabc",
    ],
)
def test_admit_refuses_unpaired_encoded_and_value_nested_secret_parameters(query):
    """Kills mutants: unpaired and value-nested secret names slipping past admission."""
    assert _refusal_message(query) == _expected_refusal("token")


def _deeply_encode(payload: str, layers: int) -> str:
    """Percent-encode ``payload`` ``layers`` times for over-cap admission rows."""
    encoded = payload
    for _ in range(layers):
        encoded = quote(encoded, safe="")
    return encoded


@pytest.mark.parametrize(
    ("query", "expected_secret"),
    [
        (_deeply_encode("token", 17) + "=abc", "token"),
        (f"q={_deeply_encode('?token=abc', 17)}", "[REDACTED]"),
        (_deeply_encode("%74oken", 17) + "=abc", "[REDACTED]"),
        (_deeply_encode("?%74oken=abc", 17), "[REDACTED]"),
    ],
)
def test_admit_refuses_over_cap_encoded_secret_names_and_values(query, expected_secret):
    """Kills mutants: over-cap name/value branches returning an admit instead of fail-closed."""
    assert _refusal_message(query) == _expected_refusal(expected_secret)


@pytest.mark.parametrize(("query", "expected_secret"), NESTED_SECRET_REFUSALS)
def test_admit_refuses_every_nested_secret_pair_shape(query, expected_secret):
    """Kills mutant: recursive admission missing name-embedded or value-nested pairs."""
    assert _refusal_message(query) == _expected_refusal(expected_secret)


@pytest.mark.parametrize(
    "query",
    [
        "feed=rss&id=7",
        "x%3Fmode%3Dgrid=1",
        "x%253Ffoo%253Dbar=1",
        "q=%3Ffoo%3Dbar",
        "design%2",
        "bypass%zz",
        "shipping%2",
    ],
)
def test_admit_still_admits_innocuous_query_parameters(query):
    target = WebhookTarget.admit(
        f"https://receiver.example/hook?{query}", host_policy=HostPolicy.unrestricted()
    )
    assert target.delivery_url() == f"https://receiver.example/hook?{query}"


def test_admit_still_admits_an_unpaired_non_secret_flag():
    """Quiet row: a valueless ordinary flag is not refused by bounded decoding."""
    target = WebhookTarget.admit("https://receiver.example/hook?flag", host_policy=HostPolicy.unrestricted())
    assert target.delivery_url().startswith("https://receiver.example/hook?")


@pytest.mark.parametrize(
    "query",
    [
        "q=a=b",
        "q=x=y",
        "x%2Fmode%3Dgrid=1",
        "x%3Amode%3Dgrid=1",
        "x%2Ftoken%3Dabc=1",
        "q=%3Dtoken%3Dabc",
        "q=a%3Dtoken%3Dabc",
        "q=a=token=abc",
        "q==token=abc",
        "q=x%3Dtoken%3Dabc",
    ],
)
def test_redacted_projection_masks_name_embedded_and_value_nested_secret_pairs(query):
    """Defense in depth: a target built past admission still projects no secret."""
    target = WebhookTarget(
        target=NormalizedUrl(f"https://receiver.example/hook?{query}", policy=HostPolicy.unrestricted())
    )
    redacted = target.redacted()
    assert "abc" not in redacted
    assert "abc" not in str(target) and "abc" not in repr(target)


@pytest.mark.parametrize("query", ["q=a=b", "q=x=y", "x%2Fmode%3Dgrid=1", "x%3Amode%3Dgrid=1"])
def test_admit_admits_ordinary_nested_and_prefixed_names(query):
    """Quiet row: ordinary nested values and slash/colon prefixes are admitted."""
    target = WebhookTarget.admit(
        f"https://receiver.example/hook?{query}", host_policy=HostPolicy.unrestricted()
    )
    assert "[REDACTED]" not in target.delivery_url()
    assert "q=" in target.delivery_url() or "mode%3Dgrid" in target.delivery_url()


@pytest.mark.parametrize(("prefix", "name"), PUNCTUATION_LEAK_CASES)
def test_admit_refuses_punctuation_prefixed_secret_names(prefix, name):
    """Kills mutant: admission segmentation missing punctuation prefixes; message names only the name."""
    for query in punctuation_leak_queries(prefix, name):
        url = f"https://receiver.example/hook?{query}"
        if prefix == "#":
            target = WebhookTarget.admit(url, host_policy=HostPolicy.unrestricted())
            assert "SECVAL7" not in target.delivery_url()
            assert "SECVAL7" not in target.redacted()
            continue
        message = _refusal_message(query)
        assert message == _expected_refusal(_expected_punctuation_secret(prefix, name, query))
        assert "SECVAL7" not in message


@pytest.mark.parametrize("escape", INVALID_UTF8_ESCAPES)
def test_admit_refuses_roster_names_with_invalid_utf8_escape_insertions(escape):
    """Kills mutant: raw admission and canonicalization disagreeing on malformed escapes (#2386)."""
    for name in sorted(SECRET_NAME_ROSTER):
        middle = len(name) // 2
        for query in (
            f"x{escape}{name}=SECVAL7",
            f"{name[:middle]}{escape}{name[middle:]}=SECVAL7",
            f"q=a{escape}{name}=SECVAL7",
        ):
            message = _refusal_message(query)
            assert "credential-shaped vocabulary" in message
            assert "SECVAL7" not in message


@pytest.mark.parametrize("query", QUIET_QUERIES)
def test_admit_admits_quiet_punctuation_prefixes(query):
    """Quiet rows: benign slash/colon/matrix prefixes are admitted without redaction."""
    target = WebhookTarget.admit(
        f"https://receiver.example/hook?{query}", host_policy=HostPolicy.unrestricted()
    )
    assert "[REDACTED]" not in target.delivery_url()
    assert "SECVAL7" not in target.delivery_url()
