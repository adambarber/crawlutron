from __future__ import annotations

from typing import Annotated

from pydantic import BaseModel, Field, model_validator

from crawlutron.models.policy_manifest import PolicyManifest
from crawlutron.models.unified_crawl_result import UnifiedCrawlResult


class UnifiedCrawlResponse(BaseModel):
    request_id: str = Field(description="Service-generated request identifier.")
    submitted_count: int = Field(description="Number of URLs accepted in the request payload.")
    policy_schema_version: str = Field(description="Policy schema version used for this execution.")
    policy_file_sha256: Annotated[
        str | None,
        Field(
            description="SHA-256 of the loaded policy file, or null when the deployment uses no policy file.",
        ),
    ] = None
    success: bool = Field(description="True if the request was processed without fatal service errors.")
    results: list[UnifiedCrawlResult] = Field(description="Per-URL crawl results in submitted order.")
    delta_summary: dict[str, object] | None = None
    policy_manifest: Annotated[
        PolicyManifest | None,
        Field(
            description="Bounded rule-level policy decisions recorded during this crawl; "
            "additive on legacy records."
        ),
    ] = None
    delivery_failures: list[int] = Field(
        default_factory=list,
        description="Submission indexes whose page result could not be delivered to the result sink.",
    )

    @model_validator(mode="after")
    def _delivery_failures_fail_success(self) -> UnifiedCrawlResponse:
        if self.delivery_failures:
            self.success = False
        return self
