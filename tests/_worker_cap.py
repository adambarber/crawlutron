"""Cap xdist workers so a battery never takes the whole machine.

Unset means the safe default (at most half the cores, never more than three);
``PYTEST_WORKER_CAP`` may only lower that plan, never raise it.
"""

from __future__ import annotations

import os

import pytest

WORKERS_ENV = "PYTEST_WORKER_CAP"
#: GitHub's runner is governed separately; leave pytest.ini's fan-out when unset there.
CI_ENV = "GITHUB_ACTIONS"
#: The ceiling on xdist workers for one run, whatever the env or ini asks for.
SAFE_WORKER_LIMIT = 3
#: A run may use at most this fraction of the machine's cores.
CORES_PER_WORKER_DIVISOR = 2


def safe_worker_cap() -> int:
    """The largest worker count this host safely gives one battery."""
    cpus = os.cpu_count() or 1
    return max(1, min(SAFE_WORKER_LIMIT, cpus // CORES_PER_WORKER_DIVISOR))


def declared_workers() -> int:
    """The cap this run asked for, or the safe default when unset."""
    text = os.environ.get(WORKERS_ENV, "")
    if not text:
        return safe_worker_cap()
    try:
        workers = int(text)
    except ValueError:
        raise pytest.UsageError(f"{WORKERS_ENV}={text!r} is not an integer worker count") from None
    if workers < 0:
        raise pytest.UsageError(f"{WORKERS_ENV}={text!r} is negative; 0 runs without xdist")
    return workers


def apply_worker_cap(config: pytest.Config) -> None:
    """Lower xdist's resolved worker plan to the safe cap; the controller only, never a worker."""
    if getattr(config, "workerinput", None) is not None:
        return
    text = os.environ.get(WORKERS_ENV, "")
    if not text and os.environ.get(CI_ENV, "").lower() == "true":
        return
    workers = min(declared_workers(), safe_worker_cap())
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
