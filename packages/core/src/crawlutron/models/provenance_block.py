"""Unsigned per-result provenance block derived from fields already on the result."""

from __future__ import annotations

from hashlib import sha256
from typing import TYPE_CHECKING, Annotated, Literal

from pydantic import BaseModel, Field

from crawlutron.models.crawl_strategy import CrawlStrategy
from crawlutron.vocabulary.identity import USER_AGENT_TOKEN

if TYPE_CHECKING:
    from crawlutron.models.unified_crawl_result import UnifiedCrawlResult

__all__ = ["ProvenanceBlock"]


def _content_hash(*values: str | None) -> str | None:
    """Sha256 over non-empty values NUL-joined, matching delta's fingerprint semantics."""
    present = [value for value in values if value]
    if not present:
        return None
    return sha256("\x00".join(present).encode("utf-8")).hexdigest()


class ProvenanceBlock(BaseModel):
    """Unsigned provenance evidence for one result, read only from existing fields."""

    schema_version: Annotated[
        Literal["1"],
        Field(description="Provenance block schema version."),
    ] = "1"
    strategy: Annotated[
        CrawlStrategy | None,
        Field(description="Strategy that produced the selected result."),
    ] = None
    ua_token: Annotated[
        str,
        Field(description="Declared crawler identity token."),
    ] = USER_AGENT_TOKEN
    robots_allowed: Annotated[
        bool | None,
        Field(description="Robots verdict when diagnostics recorded one."),
    ] = None
    robots_evaluation: Annotated[
        str | None,
        Field(description="How the robots answer was reached."),
    ] = None
    robots_source_url: Annotated[
        str | None,
        Field(description="robots.txt URL the verdict came from."),
    ] = None
    raw_content_sha256: Annotated[
        str | None,
        Field(description="Sha256 over delivered html; null when html is absent or empty."),
    ] = None
    extracted_content_sha256: Annotated[
        str | None,
        Field(description="Sha256 over delivered markdown/text; null when both are absent or empty."),
    ] = None

    @classmethod
    def from_result(cls, result: UnifiedCrawlResult) -> ProvenanceBlock:
        """Build the block from allowlisted result fields; missing inputs stay null."""
        allowed: bool | None = None
        evaluation: str | None = None
        source_url: str | None = None
        robots = result.diagnostics.get("robots")
        if isinstance(robots, dict):
            allowed_raw = robots.get("allowed")
            evaluation_raw = robots.get("evaluation")
            url_raw = robots.get("url")
            if isinstance(allowed_raw, bool):
                allowed = allowed_raw
            if isinstance(evaluation_raw, str):
                evaluation = evaluation_raw
            if isinstance(url_raw, str):
                source_url = url_raw
        return cls(
            schema_version="1",
            strategy=result.selected_strategy,
            ua_token=USER_AGENT_TOKEN,
            robots_allowed=allowed,
            robots_evaluation=evaluation,
            robots_source_url=source_url,
            raw_content_sha256=_content_hash(result.html),
            extracted_content_sha256=_content_hash(result.markdown, result.text),
        )
