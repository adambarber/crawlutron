"""Cap xdist workers from CRAWLUTRON_PYTEST_WORKERS; unset leaves the run untouched.

A cap, never a switch: it only lowers the count xdist already resolved, so it never
parallelises a serial run and never raises an explicit ``-n``.
"""

from __future__ import annotations

import os

import pytest

WORKERS_ENV = "CRAWLUTRON_PYTEST_WORKERS"


def declared_workers() -> int | None:
    """The cap this run asked for, or None when the knob is unset or empty."""
    text = os.environ.get(WORKERS_ENV, "")
    if not text:
        return None
    try:
        workers = int(text)
    except ValueError:
        raise pytest.UsageError(f"{WORKERS_ENV}={text!r} is not an integer worker count") from None
    if workers < 0:
        raise pytest.UsageError(f"{WORKERS_ENV}={text!r} is negative; 0 runs without xdist")
    return workers


def apply_worker_cap(config: pytest.Config) -> None:
    """Lower xdist's resolved worker plan to the cap; the controller only, never a worker."""
    if getattr(config, "workerinput", None) is not None:
        return
    workers = declared_workers()
    if workers is None:
        return
    resolved = config.option.numprocesses
    if not isinstance(resolved, int):
        return
    capped = min(workers, resolved)
    if capped == resolved:
        return
    config.option.numprocesses = capped
    config.option.tx = ["popen"] * capped
    if not capped:
        config.option.dist = "no"
