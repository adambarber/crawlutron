"""URLs as caller-visible carriers: secret-named pairs mask, data pairs survive (#1948)."""

from __future__ import annotations

from safe_url import HostPolicy
from safe_url.normalized_url import NormalizedUrl
from safe_url.secret_name_opinion import NameSink
from safe_url.url_redaction import redact_urls_in_text

_PROBE_SCHEME = "https:"


def _encode_controls(text: str) -> str:
    """Percent-encode C0/DEL so an attribute value cannot break a markdown line."""
    return "".join(f"%{ord(char):02X}" if ord(char) < 32 or ord(char) == 127 else char for char in text)


def caller_visible_url(raw: str, *, keep_fragment: bool = True) -> str:
    """Mask pairs in attribute text; a schemeless ``//u:p@host`` gets a probe scheme.

    The free-text door rewrites only a URL and passes a relative href, fragment or
    name; the probe scheme's userinfo masking survives after the scheme is dropped.
    """
    flattened = _encode_controls(raw)
    protocol_relative = flattened.startswith("//")
    probe = f"{_PROBE_SCHEME}{flattened}" if protocol_relative else flattened
    masked = redact_urls_in_text(
        probe, escape_controls=False, keep_fragment=keep_fragment, sink=NameSink.CALLER_VISIBLE
    )
    return masked.removeprefix(_PROBE_SCHEME) if protocol_relative else masked


def caller_visible_normalized(url: NormalizedUrl, *, policy: HostPolicy) -> NormalizedUrl:
    """The same URL as a caller may see it, re-admitted under the caller's admission policy.

    Two URLs differing only in a withheld value collapse to one identity, because a
    caller cannot tell them apart and the frontier must not see the secret twice.
    """
    masked = caller_visible_url(url.raw)
    if masked == url.raw:
        return url
    return NormalizedUrl(masked, policy=policy)
