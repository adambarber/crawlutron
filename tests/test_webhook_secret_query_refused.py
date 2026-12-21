"""A webhook URL whose query carries a secret-named parameter is refused at
admission: it would persist plaintext at rest (watches.webhook_url) and leave
at delivery time; webhook auth is policy.credentials, never URL params.
"""

import pytest

from crawlutron.models.webhook_target import WebhookTarget
from safe_url.host_policy import HostPolicy


def test_admit_refuses_secret_named_query_parameter():
    with pytest.raises(ValueError, match="token"):
        WebhookTarget.admit(
            "https://receiver.example/hook?token=secret123", host_policy=HostPolicy.unrestricted()
        )


def test_admit_still_admits_innocuous_query_parameters():
    target = WebhookTarget.admit(
        "https://receiver.example/hook?feed=rss&id=7", host_policy=HostPolicy.unrestricted()
    )
    assert target.delivery_url() == "https://receiver.example/hook?feed=rss&id=7"


@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        (
            "https://receiver.example/hook?/token=SECRET",
            "webhook URL query parameter '[REDACTED]' carries credential-shaped vocabulary"
            " and is refused; webhook auth is policy credentials, never URL params",
        ),
        (
            "https://receiver.example/hook?token=SECRET",
            "webhook URL query parameter 'token' carries credential-shaped vocabulary"
            " and is refused; webhook auth is policy credentials, never URL params",
        ),
        (
            "https://receiver.example/hook#/token=SECRET",
            "webhook URL fragment '[REDACTED]' carries credential-shaped vocabulary"
            " and is refused; webhook auth is policy credentials, never URL params",
        ),
        (
            "https://receiver.example/hook#%2Ftoken=%53ECRETVAL",
            "webhook URL fragment '[REDACTED]' carries credential-shaped vocabulary"
            " and is refused; webhook auth is policy credentials, never URL params",
        ),
        (
            "https://receiver.example/hook#%0A/token=SECRET",
            "webhook URL fragment '[REDACTED]' carries credential-shaped vocabulary"
            " and is refused; webhook auth is policy credentials, never URL params",
        ),
        (
            "https://receiver.example/hook#/token=SECRETVAL",
            "webhook URL fragment '[REDACTED]' carries credential-shaped vocabulary"
            " and is refused; webhook auth is policy credentials, never URL params",
        ),
        (
            "https://receiver.example/hook#?token=SECRET",
            "webhook URL fragment '[REDACTED]' carries credential-shaped vocabulary"
            " and is refused; webhook auth is policy credentials, never URL params",
        ),
        (
            "https://receiver.example/hook#./token=SECRET",
            "webhook URL fragment '[REDACTED]' carries credential-shaped vocabulary"
            " and is refused; webhook auth is policy credentials, never URL params",
        ),
        (
            "https://receiver.example/hook#../token=SECRET",
            "webhook URL fragment '[REDACTED]' carries credential-shaped vocabulary"
            " and is refused; webhook auth is policy credentials, never URL params",
        ),
        (
            "https://receiver.example/hook#//token=SECRET",
            "webhook URL fragment '[REDACTED]' carries credential-shaped vocabulary"
            " and is refused; webhook auth is policy credentials, never URL params",
        ),
        ("/token=SECRET", "unsupported_scheme"),
        ("?token=SECRET", "unsupported_scheme"),
        ("./../..//token=SECRET", "unsupported_scheme"),
        ("#/token=SECRET", "unsupported_scheme"),
    ],
)
def test_delimiter_prefixed_values_are_refused_without_echoing_the_secret(raw, expected):
    """Kills mutant: URL-shaped values short-circuiting admission before fragment/path scan."""
    with pytest.raises(ValueError) as caught:
        WebhookTarget.admit(raw, host_policy=HostPolicy.unrestricted())
    assert str(caught.value) == expected


@pytest.mark.parametrize(
    "raw",
    [
        "https://receiver.example/hook#?",
        "https://receiver.example/hook#./",
        "https://receiver.example/hook#../",
        "https://receiver.example/hook#//",
    ],
)
def test_delimiter_only_fragments_stay_quiet_and_are_dropped(raw):
    """Quiet row: delimiter-only fragments carry no credential vocabulary."""
    target = WebhookTarget.admit(raw, host_policy=HostPolicy.unrestricted())
    assert target.delivery_url() == "https://receiver.example/hook"
