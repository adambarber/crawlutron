"""A webhook URL whose query carries a secret-named parameter is refused at
admission: it would persist plaintext at rest (watches.webhook_url) and leave
at delivery time; webhook auth is policy.credentials, never URL params.
"""

from urllib.parse import quote

import pytest

from crawlutron.models.webhook_target import WebhookTarget
from safe_url.host_policy import HostPolicy
from safe_url.normalized_url import NormalizedUrl
from safe_url.secret_name_opinion import SECRET_NAME_ROSTER
from tests._nested_secret_fixtures import (
    INVALID_UTF8_ESCAPES,
    PUNCTUATION_LEAK_CASES,
    QUIET_QUERIES,
    punctuation_leak_queries,
)


def _refusal_message(query: str) -> str:
    """The admission refusal message for one raw query, never echoing its value."""
    url = f"https://receiver.example/hook?{query}"
    with pytest.raises(ValueError, match="credential-shaped vocabulary") as caught:
        WebhookTarget.admit(url, host_policy=HostPolicy.unrestricted())
    return str(caught.value)


def test_admit_refuses_secret_named_query_parameter():
    with pytest.raises(ValueError, match="token"):
        WebhookTarget.admit(
            "https://receiver.example/hook?token=secret123", host_policy=HostPolicy.unrestricted()
        )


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
    assert "token" in message and "abc" not in message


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
    assert "abc" not in _refusal_message(query)


def _deeply_encode(payload: str, layers: int) -> str:
    """Percent-encode ``payload`` ``layers`` times for over-cap admission rows."""
    encoded = payload
    for _ in range(layers):
        encoded = quote(encoded, safe="")
    return encoded


@pytest.mark.parametrize(
    "query",
    [
        _deeply_encode("token", 17) + "=abc",
        f"q={_deeply_encode('?token=abc', 17)}",
        _deeply_encode("%74oken", 17) + "=abc",
        _deeply_encode("?%74oken=abc", 17),
    ],
)
def test_admit_refuses_over_cap_encoded_secret_names_and_values(query):
    """Kills mutants: over-cap name/value branches returning an admit instead of fail-closed."""
    assert "abc" not in _refusal_message(query)


@pytest.mark.parametrize(
    "query",
    [
        "x%3Dtoken%3Dabc=1",
        "%3Dtoken%3Dabc=1",
        "x%2Ftoken%3Dabc=1",
        "x%3Atoken%3Dabc=1",
        "x%3Dtoken%3Dabc",
        "q=%3Dtoken%3Dabc",
        "q=a%3Dtoken%3Dabc",
        "q=a%3Dtoken%3Dabc=1",
        "q=a=token=abc",
        "q==token=abc",
        "q=x%3Dtoken%3Dabc",
    ],
)
def test_admit_refuses_every_nested_secret_pair_shape(query):
    """Kills mutant: recursive admission missing name-embedded or value-nested pairs."""
    message = _refusal_message(query)
    assert "token" in message and "abc" not in message


@pytest.mark.parametrize(
    "query",
    ["feed=rss&id=7", "x%3Fmode%3Dgrid=1", "x%253Ffoo%253Dbar=1", "q=%3Ffoo%3Dbar"],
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
        assert name in message and "SECVAL7" not in message, message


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
