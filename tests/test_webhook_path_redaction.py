"""#1815: a webhook credential lives in the PATH, not the query string.

The secret is a segment after an endpoint marker (Slack /services, Discord
/api/webhooks, Teams /webhookb2); everything after it is masked, pinned whole.
"""

from __future__ import annotations

import pytest

from safe_url.url_redaction import redact_url

#: Vendor HOSTS are deliberately left out: the rule is path-based, and a
#: vendor-shaped URL trips secret scanning for a value that is only a placeholder.
WEBHOOK_PATH_CASES = [
    (
        "https://hooks.example.com/services/t00000000/b00000000/xxxxxxxxxxxxxxxxxxxxxxxx",
        "https://hooks.example.com/services/[REDACTED]",
    ),
    (
        "https://chat.example.com/api/webhooks/123456789/abcdefghijklmnopqrstuvwxyz012345",
        "https://chat.example.com/api/webhooks/[REDACTED]",
    ),
    (
        "https://notify.example.com/webhookb2/7f8e9d/IncomingWebhook/deadbeef/cafe",
        "https://notify.example.com/webhookb2/[REDACTED]",
    ),
    ("https://team.example.com/hooks/9f2a-uuid-4b1c", "https://team.example.com/hooks/[REDACTED]"),
]

BENIGN_PATH_URLS = [
    "https://example.com/blog/hooks-and-lines",
    "https://example.com/docs/webhooks-guide/intro",
]
#: A non-webhook ``/services/`` path is over-masked by design: over-masking a
#: segment that holds no credential costs log detail, never a leak.
KNOWN_OVER_MASK = "https://example.com/services/pricing/enterprise"


@pytest.mark.parametrize(
    ("url", "expected"),
    WEBHOOK_PATH_CASES,
    ids=["slack", "discord", "teams", "mattermost"],
)
def test_a_webhook_credential_in_the_path_is_masked(url, expected):
    """The segment after a webhook-endpoint marker IS the credential (#1815)."""
    assert redact_url(url) == expected


@pytest.mark.parametrize("url", BENIGN_PATH_URLS)
def test_a_similar_looking_path_is_not_over_masked(url):
    """Only a whole marker segment starts the masked tail: prose slugs survive."""
    assert redact_url(url) == url


def test_the_over_mask_direction_is_the_safe_one():
    """A plain /services/ path loses its tail rather than risking a credential."""
    assert redact_url(KNOWN_OVER_MASK) == "https://example.com/services/[REDACTED]"
