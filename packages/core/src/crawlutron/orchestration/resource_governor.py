"""The one process admission chokepoint (swappable for a distributed coordinator)."""

from __future__ import annotations

from contextlib import AbstractAsyncContextManager
from typing import TYPE_CHECKING, Protocol

from crawlutron.runtime import process_state
from crawlutron.runtime.pressure_sizing import (
    TaskRamBudget,
    build_admission_gate,
    build_admission_policy,
    derive_browser_pool_size,
)
from crawlutron.runtime.resource_budget import doc_worker_count
from crawlutron.vocabulary.limits import DEFAULT_MAX_CONCURRENT_PAGES
from crawlutron_admit import Granted, Want
from crawlutron_admit.sensing.pressure_gates import ResourceGate
from crawlutron_admit.sensing.pressure_memory import read_memory_stats

if TYPE_CHECKING:
    from crawlutron_admit import AdmissionGate

__all__ = [
    "ResourceGovernor",
    "build_resource_governor",
    "install_resource_governor",
    "resource_gate",
    "resource_governor",
]


class ResourceGovernor(Protocol):
    """The single admission door; the lease stays live until the caller exits it."""

    def admit(self, want: Want) -> AbstractAsyncContextManager[Granted]: ...


def build_resource_governor(gate: ResourceGate) -> AdmissionGate:
    """Derive the one RAM budget once, from the process gauge.

    The ceiling is the fixed process default, never a caller's
    max_concurrent_pages: one shared chokepoint cannot be resized by one crawl.
    """
    budget = TaskRamBudget(doc_workers=doc_worker_count())
    return build_admission_gate(
        gate,
        build_admission_policy(
            read_memory_stats().total_bytes or 0,
            pool_size=derive_browser_pool_size(),
            max_concurrent_pages=DEFAULT_MAX_CONCURRENT_PAGES,
            budget=budget,
        ),
        budget=budget,
    )


_gate: ResourceGate | None = None
_governor: ResourceGovernor | None = None


def resource_gate() -> ResourceGate:
    """The one process gate: the governor's gauges and the loop-lag sampler live here.

    The probe is wired on that gate, so it only samples once the lifespan starts it.
    """
    global _gate
    if _gate is None:
        _gate = ResourceGate(lag_probe_enabled=True)
    return _gate


def resource_governor() -> ResourceGovernor:
    """The one process-wide governor, derived from the process gate's gauges."""
    global _governor
    if _governor is None:
        _governor = build_resource_governor(resource_gate())
    return _governor


def install_resource_governor(governor: ResourceGovernor) -> None:
    """Swap the governor (a cross-process coordinator) without touching call sites."""
    global _governor
    _governor = governor


def _reset() -> None:
    # Stop the sampler before dropping the reference: a reset during service would
    # otherwise orphan a probe task that ticks forever on a gate nothing reads.
    global _gate, _governor
    if _gate is not None:
        _gate.close()
    _gate = None
    _governor = None


def _has() -> bool:
    return _gate is not None or _governor is not None


process_state.register(__name__, _reset, _has)
