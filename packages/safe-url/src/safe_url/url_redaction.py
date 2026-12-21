"""URL redaction: thin projections over one identity and one credential predicate."""

from __future__ import annotations

from safe_url.credential import finding as _identity_finding
from safe_url.projection import project_url as project_url
from safe_url.projection import redact_url as redact_url
from safe_url.redaction_outcome import CredentialFinding, UnparseableFinding
from safe_url.redaction_outcome import redacted_marker as _outcome_marker
from safe_url.secret_name_opinion import NameSink
from safe_url.secret_name_opinion import is_secret_name as _opinion
from safe_url.text_redaction import mask_text
from safe_url.url_identity import UrlIdentity

__all__ = [
    "credential_finding",
    "is_secret_name",
    "mask_urls_for_display",
    "redact_urls_in_text",
    "redacted_marker",
]


def redacted_marker() -> str:
    """The one mask literal, as a delegation door for serializers (#660)."""
    return _outcome_marker()


is_secret_name = _opinion


def credential_finding(
    value: str,
    *,
    sink: NameSink = NameSink.LOG,
) -> CredentialFinding | UnparseableFinding | None:
    """The first typed finding over both identity forms, or None when quiet."""
    identity = UrlIdentity.of(value)
    return _identity_finding(identity, sink=sink)


_LOG_ESCAPES: dict[str, str] = {"\r": "\\r", "\n": "\\n", "\t": "\\t"}
for _code in range(128):
    if (_code < 32 or _code == 127) and chr(_code) not in _LOG_ESCAPES:
        _LOG_ESCAPES[chr(_code)] = f"\\x{_code:02x}"
for _code in range(0x80, 0xA0):
    _LOG_ESCAPES[chr(_code)] = f"\\x{_code:02x}"
for _code in (0x2028, 0x2029):
    _LOG_ESCAPES[chr(_code)] = f"\\u{_code:04x}"
_LOG_ESCAPE_TABLE = str.maketrans(_LOG_ESCAPES)


def redact_urls_in_text(
    text: str, *, mask_path: bool = False, keep_fragment: bool = False, escape_controls: bool = True
) -> str:
    """Every ASCII-whitespace token's safe form in LOG text, with controls escaped (#660)."""
    masked = mask_text(text, mask_path=mask_path, keep_fragment=keep_fragment, sink=NameSink.LOG)
    if not escape_controls:
        return masked
    return masked.translate(_LOG_ESCAPE_TABLE)


def mask_urls_for_display(text: str, *, keep_fragment: bool = False) -> str:
    """Every ASCII-whitespace token's safe form in CALLER-VISIBLE text -- never for logs (#1995)."""
    return mask_text(text, mask_path=False, keep_fragment=keep_fragment, sink=NameSink.CALLER_VISIBLE)
