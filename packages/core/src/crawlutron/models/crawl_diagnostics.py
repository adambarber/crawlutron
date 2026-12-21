"""The diagnostics record a crawl result carries -- the declared key-set."""

from typing import TypedDict

from crawlutron.models.browser_profile_record import BrowserProfileRecord
from crawlutron.models.content_metrics import ContentMetrics
from crawlutron.models.cooldown_diagnostics import CooldownDiagnostics
from crawlutron.models.discovery_diagnostics import DiscoveryDiagnostics
from crawlutron.models.fetch_envelope import RetryDiagnostics
from crawlutron.models.intercepted_xhr_record import InterceptedXhrRecord
from crawlutron.models.json_value import JsonValue
from crawlutron.models.request_profile_diagnostics import RequestProfileDiagnostics
from crawlutron.models.robots_diagnostics import RobotsDiagnostics
from crawlutron.models.screenshot_diagnostics import ScreenshotDiagnostics


class RuntimeDiagnostics(TypedDict, total=False):
    """The ``diagnostics["runtime"]`` block: what the strategy observed."""

    elapsed_ms: int | float
    final_url: str
    error: str


class CrawlDiagnostics(TypedDict, total=False):
    """The result's diagnostics bag: every top-level key a consumer reads.

    Producers may add keys; each added key a consumer reads must be declared
    here, so the bag's read surface is typed end to end.
    """

    retryable: bool
    error_code: str
    circuit_breaker: bool
    runtime: RuntimeDiagnostics
    retry: RetryDiagnostics
    request_profile: RequestProfileDiagnostics
    decompression_failed: bool
    content_metrics: ContentMetrics
    cooldown: CooldownDiagnostics
    discovery: DiscoveryDiagnostics
    robots: RobotsDiagnostics
    sitemap_lastmod: dict[str, str]
    url_budget_seconds: int | float
    next_page_url: str
    js_endpoints: list[dict[str, str]]
    cache: str
    conditional: dict[str, str]
    browser_profile: BrowserProfileRecord
    frames: list[JsonValue]
    forms: list[JsonValue]
    intercepted_xhr: list[InterceptedXhrRecord]
    screenshot: list[ScreenshotDiagnostics]
    robots_diag: JsonValue
    # Why admission refused a want that was never dispatched, so a caller can tell
    # a permanent OVERSIZE from a sensor gone STALE (#1791).
    admission_refusal: str
    # Extraction duration observed by the strategy's extraction phase.
    extraction_ms: int | float
