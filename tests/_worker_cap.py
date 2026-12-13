"""Cap xdist workers from CRAWLUTRON_PYTEST_WORKERS; unset leaves the run untouched.

The suite pins ``-n 8`` for the full battery, and several concurrent local lanes
multiply that into an OOM, so an operator can dial one run down without editing addopts.
"""

from __future__ import annotations

import os

import pytest

WORKERS_ENV = "CRAWLUTRON_PYTEST_WORKERS"


def declared_workers() -> int | None:
    """The override this run asked for, or None when the knob is unset or empty."""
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
    """Rewrite xdist's resolved worker plan: the controller only, never a worker."""
    if getattr(config, "workerinput", None) is not None:
        return
    workers = declared_workers()
    if workers is None:
        return
    config.option.numprocesses = workers
    config.option.tx = ["popen"] * workers
    if not workers:
        config.option.dist = "no"
