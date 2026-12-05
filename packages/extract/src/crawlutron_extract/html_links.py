"""Link collection: anchor resolution, <base href>, safe_url admission.
Collected document-wide for frontier discovery.
"""

from __future__ import annotations

from crawlutron_extract._html_common import AnchorScanner
from crawlutron_extract.limits import ExtractLimits
from crawlutron_extract.url_carrier import caller_visible_normalized
from safe_url import HostPolicy, NormalizedUrl, admit_or_none


class LinkCollector(AnchorScanner):
    """Collects and admits <a> links during one parse pass."""

    def __init__(self, limits: ExtractLimits, policy: HostPolicy | None = None) -> None:
        super().__init__()
        self._limits = limits
        self._links: list[NormalizedUrl] = []
        self._seen_links: set[str] = set()
        self._links_refused = 0
        self._links_truncated = False
        self._base_url: NormalizedUrl | None = None
        self._policy = policy

    def set_base_url(self, base_url: NormalizedUrl | None) -> None:
        self._base_url = base_url

    def is_in_link(self) -> bool:
        return self.in_link

    def on_anchor(self, href: str, text: str, rel: tuple[str, ...]) -> None:
        """Admit one closed anchor: resolve, dedupe, cap."""
        if not text and not href:
            return
        url = href
        if self._base_url is not None:
            resolved = self._base_url.resolve(url)
            if resolved is not None:
                url = resolved._raw
        admitted = admit_or_none(url, policy=self._policy) if self._policy is not None else None
        if admitted is None:
            self._links_refused += 1
        else:
            self._collect(admitted)

    def result(self) -> tuple[list[NormalizedUrl], int]:
        return self._links, self._links_refused

    def add_link(self, link: NormalizedUrl) -> None:
        """Collect a link a caller already admitted through its own policy."""
        self._collect(link, truncated=False)

    def add_links_refused(self, count: int) -> None:
        self._links_refused += count

    def _collect(self, admitted: NormalizedUrl, *, truncated: bool = True) -> None:
        """Append the caller-visible form once, respecting the cap."""
        visible = caller_visible_normalized(admitted, policy=admitted.policy)
        if visible.raw in self._seen_links:
            return
        self._seen_links.add(visible.raw)
        if len(self._links) >= self._limits.max_links:
            if truncated:
                self._links_truncated = True
            return
        self._links.append(visible)
