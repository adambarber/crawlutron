"""URLs as caller-visible carriers: secret-named pairs mask, data pairs survive (#1948)."""

from __future__ import annotations

from safe_url import HostPolicy
from safe_url.normalized_url import NormalizedUrl
from safe_url.secret_name_opinion import NameSink
from safe_url.url_redaction import redact_urls_in_text


def caller_visible_url(raw: str, *, keep_fragment: bool = True) -> str:
    """Mask secret-named pairs in text that CONTAINS a URL at the caller-visible sink.

    Attribute values include relative hrefs, fragments and plain names, so the
    free-text door is the right one: a URL is rewritten, anything else passes.
    """
    return redact_urls_in_text(
        raw, escape_controls=False, keep_fragment=keep_fragment, sink=NameSink.CALLER_VISIBLE
    )


def caller_visible_normalized(url: NormalizedUrl, *, policy: HostPolicy) -> NormalizedUrl:
    """The same URL as a caller may see it, re-admitted under the caller's admission policy.

    Two URLs differing only in a withheld value collapse to one identity, because a
    caller cannot tell them apart and the frontier must not see the secret twice.
    """
    masked = caller_visible_url(url.raw)
    if masked == url.raw:
        return url
    return NormalizedUrl(masked, policy=policy)
