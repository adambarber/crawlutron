"""Cap xdist workers from PYTEST_WORKER_CAP; unset leaves the run untouched.

A cap, never a switch: it only lowers xdist's resolved count, so it never parallelises
a serial run nor raises ``-n``; the name stays out of the ``CRAWLUTRON_`` namespace.
"""

from __future__ import annotations

import os

import pytest

WORKERS_ENV = "PYTEST_WORKER_CAP"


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
    resolved = getattr(config.option, "numprocesses", None)
    if not isinstance(resolved, int):
        return
    capped = min(workers, resolved)
    if capped == resolved:
        return
    config.option.numprocesses = capped
    config.option.tx = ["popen"] * capped
    if not capped:
        config.option.dist = "no"
