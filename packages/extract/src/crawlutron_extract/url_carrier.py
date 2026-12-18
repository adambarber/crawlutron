"""URLs as caller-visible carriers: secret-named pairs mask, data pairs survive (#1948)."""

from __future__ import annotations

from safe_url import HostPolicy
from safe_url.normalized_url import NormalizedUrl
from safe_url.url_redaction import mask_urls_for_display, redacted_marker

#: URL-named attributes the package reads as carriers: href (links, meta, schema
#: LINK), src (markdown images, frames), action (forms).
URL_ATTRIBUTES = frozenset({"href", "src", "action"})

#: Document-valued attributes: srcdoc carries a sub-document, not a URL, so it is
#: masked like frame src (URL spans only) and never URL-encoded.
DOCUMENT_ATTRIBUTES = frozenset({"srcdoc"})


def _encode_controls(text: str) -> str:
    """Percent-encode C0/DEL so an attribute value cannot break a markdown line."""
    return "".join(f"%{ord(char):02X}" if ord(char) < 32 or ord(char) == 127 else char for char in text)


def caller_visible_url(raw: str, *, keep_fragment: bool = True) -> str:
    """Encode controls, then mask the URL: masking first would end a span inside userinfo.

    A control char in userinfo otherwise truncates the authority before its ``@`` (#1948).
    """
    return mask_urls_for_display(
        _encode_controls(raw),
        keep_fragment=keep_fragment,
    )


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
    try:
        return NormalizedUrl(masked, policy=policy)
    except ValueError:
        return NormalizedUrl(f"{url.origin}/{redacted_marker()}", policy=policy)
