"""URLs as caller-visible carriers: secret-named pairs mask, data pairs survive (#1948)."""

from __future__ import annotations

from safe_url import HostPolicy
from safe_url.normalized_url import NormalizedUrl
from safe_url.secret_name_opinion import NameSink
from safe_url.url_redaction import redact_urls_in_text


def _encode_controls(text: str) -> str:
    """Percent-encode C0/DEL so an attribute value cannot break a markdown line."""
    return "".join(f"%{ord(char):02X}" if ord(char) < 32 or ord(char) == 127 else char for char in text)


def caller_visible_url(raw: str, *, keep_fragment: bool = True) -> str:
    """Mask an attribute value's URL and pairs, then encode its controls.

    A relative href, fragment or name passes through, and a schemeless ``//user:pass@host``
    is masked by the door itself; controls are encoded after masking so a span still ends.
    """
    masked = redact_urls_in_text(
        raw, escape_controls=False, keep_fragment=keep_fragment, sink=NameSink.CALLER_VISIBLE
    )
    return _encode_controls(masked)


def caller_visible_text(raw: str) -> str:
    """Caller-visible attribute text that is not a URL: only its controls are encoded."""
    return _encode_controls(raw)


def caller_visible_normalized(url: NormalizedUrl, *, policy: HostPolicy) -> NormalizedUrl:
    """The same URL as a caller may see it, re-admitted under the caller's admission policy.

    Two URLs differing only in a withheld value collapse to one identity, because a
    caller cannot tell them apart and the frontier must not see the secret twice.
    """
    masked = caller_visible_url(url.raw)
    if masked == url.raw:
        return url
    return NormalizedUrl(masked, policy=policy)
