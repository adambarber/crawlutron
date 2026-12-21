"""JS endpoints: fetch/axios/$.ajax/xhr.open literals admitted via safe_url.

A regex heuristic over script bodies (no JS parser); a URL in a comment is
still admitted; results are deduped and capped.
"""

from __future__ import annotations

from crawlutron_extract._html_common import prepare
from crawlutron_extract.limits import ExtractLimits
from crawlutron_extract.url_carrier import project_reference
from safe_url import HostPolicy, NormalizedUrl
from safe_url.safe_regex import compile_bounded, match_bounded

__all__ = ["extract_js_endpoints"]

_FETCH_RE = compile_bounded(r"""(?i)(?:fetch|axios\.\w+|\$\.ajax)\s*\(\s*["']([^"']+)["']""")
_XHR_OPEN_RE = compile_bounded(
    r"""(?i)(?:xmlhttprequest|xhr)\.open\s*\(\s*["'][A-Z]+["'],\s*["']([^"']+)["']"""
)
_TEMPLATE_RE = compile_bounded(r"""(?i)(?:fetch|axios\.\w+|\$.ajax|xhr\.open)\s*\(\s*`([^`]+)`""")


def extract_js_endpoints(
    html: bytes | str,
    source_url: str | NormalizedUrl | None,
    *,
    limits: ExtractLimits | None = None,
) -> list[NormalizedUrl]:
    """Admitted JS endpoint URLs, in first-seen order, deduped and capped."""
    text, base, limits = prepare(html, source_url, limits)

    endpoints: list[NormalizedUrl] = []
    seen: set[str] = set()
    for pattern in (_FETCH_RE, _XHR_OPEN_RE, _TEMPLATE_RE):
        for match in match_bounded(pattern, text, op="finditer"):
            literal = match.group(1).strip()
            if not literal:
                continue
            outcome = project_reference(
                literal,
                base=base,
                policy=HostPolicy.unrestricted(),
                keep_fragment=True,
            )
            admitted = outcome.resolved if outcome.refusal is None else None
            if admitted is None or admitted.raw in seen:
                continue
            seen.add(admitted.raw)
            if len(endpoints) >= limits.max_links:
                return endpoints
            endpoints.append(admitted)
    return endpoints
