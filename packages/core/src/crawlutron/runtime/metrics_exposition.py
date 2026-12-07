"""Prometheus exposition: the record, the families, and the renderer that paints them.

Split from ``metrics`` so the store (counting) and its text surface (rendering)
change independently; this module owns the vocabulary both sides speak.
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass, field

#: The process-local gauge readings the renderer paints, keyed by declared field name.
Gauges = Mapping[str, float]


@dataclass(frozen=True)
class CountersSnapshot:
    """One read of every counter, as one typed record."""

    crawl_requests_total: float = 0.0
    crawl_requests_accepted_total: float = 0.0
    crawl_results_total: float = 0.0
    crawl_success_total: float = 0.0
    crawl_failure_total: float = 0.0
    crawl_errors_total: float = 0.0
    total_elapsed_ms: float = 0.0
    search_requests_total: float = 0.0
    search_results_total: float = 0.0
    search_errors_total: float = 0.0
    search_total_elapsed_ms: float = 0.0
    resource_throttle_batches_total: float = 0.0
    extraction_doc_pool_unavailable_total: float = 0.0
    auth_refusals_total: float = 0.0
    key_verify_throttle_trips_total: float = 0.0
    anonymous_throttle_refusals_total: float = 0.0
    admin_auth_failures_total: float = 0.0
    strategy_counts: dict[str, float] = field(default_factory=dict)
    classification_counts: dict[str, float] = field(default_factory=dict)
    search_provider_counts: dict[str, float] = field(default_factory=dict)
    caller_counts: dict[str, float] = field(default_factory=dict)
    search_caller_counts: dict[str, float] = field(default_factory=dict)


@dataclass(frozen=True)
class ExpositionFamily:
    """One declared exposition family: name, help, kind, label, source."""

    name: str
    help_text: str = ""
    kind: str = "counter"  # "counter" or "gauge"
    label: str | None = None  # label key; None for a bare series
    field: str = ""  # attribute on the snapshot (or the store, when store=True)
    store: bool = False  # gauges read the process-local store, never the record
    elapsed_ms: bool = False  # a millisecond field rendered as seconds
    caller_detail: bool = False  # gated behind the operator token
    header: bool = True  # False: legacy labelled families emitted bare (no HELP/TYPE)
    fmt: str = ""  # explicit float format; bare counters render str(value)


FAMILIES: tuple[ExpositionFamily, ...] = (
    ExpositionFamily(
        "crawler_crawl_requests_total", "Total crawl requests received.", field="crawl_requests_total"
    ),
    ExpositionFamily(
        "crawler_crawl_requests_accepted_total",
        "Total crawl requests accepted via webhook callback (HTTP 202).",
        field="crawl_requests_accepted_total",
    ),
    ExpositionFamily(
        "crawler_crawl_results_total", "Total crawl results produced.", field="crawl_results_total"
    ),
    ExpositionFamily(
        "crawler_crawl_success_total", "Total successful crawl results.", field="crawl_success_total"
    ),
    ExpositionFamily(
        "crawler_crawl_failure_total", "Total failed crawl results.", field="crawl_failure_total"
    ),
    ExpositionFamily(
        "crawler_crawl_errors_total", "Total rejected/invalid crawl requests.", field="crawl_errors_total"
    ),
    ExpositionFamily(
        "crawler_search_requests_total", "Total web search requests received.", field="search_requests_total"
    ),
    ExpositionFamily(
        "crawler_search_results_total", "Total web search results returned.", field="search_results_total"
    ),
    ExpositionFamily(
        "crawler_search_errors_total", "Total failed web search requests.", field="search_errors_total"
    ),
    ExpositionFamily(
        "crawler_extraction_doc_pool_unavailable_total",
        "Document-extraction acquisitions degraded: no pool worker was available within the budget.",
        field="extraction_doc_pool_unavailable_total",
    ),
    ExpositionFamily(
        "crawler_anonymous_throttle_refusals_total",
        "Anonymous-IP requests refused past the anonymous budget (429).",
        field="anonymous_throttle_refusals_total",
    ),
    ExpositionFamily(
        "crawler_auth_refusals_total",
        "Credential refusals (HTTP 401) at the single auth funnel.",
        field="auth_refusals_total",
    ),
    ExpositionFamily(
        "crawler_key_verify_throttle_trips_total",
        "Requests refused by the key-verify meter's fail-closed cooldown (429).",
        field="key_verify_throttle_trips_total",
    ),
    ExpositionFamily(
        "crawler_admin_auth_failures_total",
        "Failed admin-token guesses against the shared admin bucket (#659 lockout ladder).",
        field="admin_auth_failures_total",
    ),
    ExpositionFamily(
        "crawler_search_results_by_provider_total",
        "Total web search results returned, per provider.",
        label="provider",
        field="search_provider_counts",
    ),
    ExpositionFamily(
        "crawler_crawl_requests_by_caller_total",
        "Crawl requests received, per caller id.",
        label="caller",
        field="caller_counts",
        caller_detail=True,
    ),
    ExpositionFamily(
        "crawler_search_requests_by_caller_total",
        "Search requests received, per caller id.",
        label="caller",
        field="search_caller_counts",
        caller_detail=True,
    ),
    ExpositionFamily(
        "crawler_search_seconds_total",
        "Total wall-clock time spent on web searches (seconds).",
        field="search_total_elapsed_ms",
        elapsed_ms=True,
    ),
    ExpositionFamily(
        "crawler_crawl_seconds_total",
        "Total wall-clock time spent crawling (seconds).",
        field="total_elapsed_ms",
        elapsed_ms=True,
    ),
    ExpositionFamily(
        "crawler_strategy_results_total",
        label="strategy",
        field="strategy_counts",
        header=False,
    ),
    ExpositionFamily(
        "crawler_result_classification_total",
        label="classification",
        field="classification_counts",
        header=False,
    ),
    ExpositionFamily(
        "crawler_resource_memory_utilization",
        "Current memory usage as a fraction of the cgroup memory limit (or host RAM)."
        " >1 means over the hard ceiling.",
        kind="gauge",
        field="resource_memory_utilization",
        store=True,
        fmt=".4f",
    ),
    ExpositionFamily(
        "crawler_resource_cpu_utilization",
        "Current CPU utilization as a fraction of the cgroup CPU quota (or manual budget)."
        " >1 means over budget / being throttled.",
        kind="gauge",
        field="resource_cpu_utilization",
        store=True,
        fmt=".4f",
    ),
    ExpositionFamily(
        "crawler_resource_throttle_batches_total",
        "Crawl batches shrunk by resource admission control (memory and/or CPU pressure).",
        field="resource_throttle_batches_total",
    ),
    ExpositionFamily(
        "crawler_cookie_writes_refused",
        "Shared cookie writes refused because persistence has no encryption key configured."
        " Non-zero means cookies set during crawls are not being persisted (a gauge:"
        " process-local, so it resets with the process).",
        kind="gauge",
        field="cookie_writes_refused",
        store=True,
        fmt=".0f",
    ),
)
COUNTER_FAMILIES = tuple(f for f in FAMILIES if f.kind == "counter" and f.label is None and f.header)


def escape_label_value(value: str) -> str:
    return value.replace("\\", "\\\\").replace('"', '\\"').replace("\n", "\\n")


def family_value(family: ExpositionFamily, record: CountersSnapshot, gauges: Gauges) -> str:
    value = gauges[family.field] if family.store else getattr(record, family.field)
    if family.elapsed_ms:
        return f"{value / 1000.0:.3f}"
    if family.fmt:
        return f"{value:{family.fmt}}"
    return f"{value}"


def family_lines(family: ExpositionFamily, record: CountersSnapshot, gauges: Gauges) -> list[str]:
    """One family's exposition block: HELP, TYPE, then its series."""
    lines: list[str] = []
    if family.header:
        lines = [f"# HELP {family.name} {family.help_text}", f"# TYPE {family.name} {family.kind}"]
    if family.label is None:
        lines.append(f"{family.name} {family_value(family, record, gauges)}")
    else:
        counts: dict[str, float] = getattr(record, family.field)
        lines.extend(
            f'{family.name}{{{family.label}="{escape_label_value(key)}"}} {value}'
            for key, value in sorted(counts.items())
        )
    return lines


def render_exposition(record: CountersSnapshot, gauges: Gauges, *, caller_detail: bool) -> str:
    """Render the Prometheus text exposition for one counters record."""
    lines: list[str] = []
    for family in FAMILIES:
        if family.caller_detail and not caller_detail:
            continue
        lines.extend(family_lines(family, record, gauges))
    return "\n".join(lines) + "\n"
