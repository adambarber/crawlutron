"""#1815: a webhook delivery URL is a secret by construction.

The credential lives in the PATH and its vocabulary belongs to the vendor, so no
marker list can enumerate it; the projection masks the whole path instead.
"""

from __future__ import annotations

import pytest

from crawlutron.models.webhook_target import WebhookTarget
from safe_url.host_policy import HostPolicy
from safe_url.normalized_url import NormalizedUrl
from safe_url.url_redaction import redact_url

#: One URL per vendor path SHAPE a marker list misses (Telegram bot-token, IFTTT
#: key, Twilio account SID, generic notify token) -- any host, any vocabulary.
DELIVERY_URL_CASES = [
    ("https://api.example.com/bot123456:AAHtokenVALUE/sendMessage", "AAHtokenVALUE"),
    ("https://maker.example.com/trigger/x/with/key/KEYVALUE", "KEYVALUE"),
    ("https://api.example.com/2010-04-01/Accounts/ACxSECRET/Messages.json", "ACxSECRET"),
    ("https://notify.example.com/notify/SECRETVALUE", "SECRETVALUE"),
]

SECRET_QUERY_URLS = [
    ("https://hooks.example.com/hook?token=TOKVAL", "TOKVAL"),
    ("https://hooks.example.com/hook?api_key=KEYVAL", "KEYVAL"),
]


def _target(url: str) -> WebhookTarget:
    """A target built past admission: the projection is the defence in depth."""
    return WebhookTarget(target=NormalizedUrl(url, policy=HostPolicy.unrestricted()))


@pytest.mark.parametrize(
    ("url", "secret"),
    DELIVERY_URL_CASES,
    ids=["telegram", "ifttt", "twilio", "generic-notify"],
)
def test_the_projection_masks_the_whole_path(url, secret):
    """Whatever the vendor's path vocabulary, no path secret survives (#1815)."""
    redacted = _target(url).redacted()
    assert secret not in redacted, f"{secret} leaked verbatim: {redacted}"


def test_the_projection_keeps_the_host_and_drops_the_path():
    """The log stays diagnosable: scheme and host survive, the path does not."""
    target = _target("https://hooks.example.com/services/t000/b000/xxxx")
    assert target.redacted() == "https://hooks.example.com/[REDACTED]"


@pytest.mark.parametrize(("url", "secret"), SECRET_QUERY_URLS, ids=["token", "api_key"])
def test_the_projection_still_masks_a_secret_query(url, secret):
    """Query masking still routes through redact_url, path mask beside it."""
    redacted = _target(url).redacted()
    assert secret not in redacted, f"{secret} leaked verbatim: {redacted}"
    assert "[REDACTED]" in redacted


def test_an_ordinary_page_url_is_not_over_masked():
    """The generic log door sees crawled page URLs: /services/pricing is a path."""
    url = "https://example.com/docs/services/pricing"
    assert redact_url(url) == url


@pytest.mark.parametrize(
    "url",
    ["https://example.com/hook?token=TOKVAL", "https://user:pass@example.com/hook"],
    ids=["query", "userinfo"],
)
def test_the_log_door_still_masks_query_and_userinfo(url):
    """Reverting the path markers must not weaken the query or userinfo laws."""
    redacted = redact_url(url)
    assert "TOKVAL" not in redacted and "user:" not in redacted and "pass@" not in redacted
