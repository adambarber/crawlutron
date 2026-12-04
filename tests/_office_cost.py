"""CPU-cost ratio instrument for the office scan bounds.

The regex rows and the strip rows share one n-vs-2n measurement; a second copy is
how one side silently stops measuring what its name claims.
"""

from __future__ import annotations

import gc
import time
from collections.abc import Callable, Generator
from contextlib import contextmanager

#: Below this the clock measures scheduler jitter, so the cell is capped instead.
RATIO_FLOOR_MS = 0.5
#: A cheap cell must stay cheap: a quadratic rescan of the same input takes seconds.
CHEAP_CEILING_MS = 25.0
#: Doubling the input may not more than double the work: a quadratic rescan quadruples it.
MAX_RATIO = 3.0
RUNS = 3


def fastest(run: Callable[[], object]) -> float:
    """Cost in CPU milliseconds: the fastest of ``RUNS``, the jitter-free measurement.

    ``process_time`` counts this process's CPU only, so a descheduled worker does not
    inflate one side of a comparison.
    """
    best = float("inf")
    for _ in range(RUNS):
        start = time.process_time()
        run()
        best = min(best, time.process_time() - start)
    return best * 1000.0


@contextmanager
def parked_collector() -> Generator[None]:
    """Measure with the collector parked: a collection on one side is noise, not work."""
    gc.collect()
    gc.disable()
    try:
        yield
    finally:
        gc.enable()


def assert_doubles_once(n_cost: float, double_cost: float, label: str) -> None:
    """Doubling the input may not more than double the work."""
    if n_cost >= RATIO_FLOOR_MS:
        assert double_cost <= MAX_RATIO * n_cost, (
            f"{label}: {n_cost:.3f}ms at n, {double_cost:.3f}ms at 2n, ratio {double_cost / n_cost:.2f}"
        )
    else:
        assert double_cost <= CHEAP_CEILING_MS, (
            f"{label}: {n_cost:.3f}ms at n, {double_cost:.3f}ms at 2n (cheap cell ran away)"
        )


def row_costs(unit: str, size: int, run: Callable[[str], object]) -> tuple[float, float]:
    """The n and 2n costs of ``run``, both inputs built before the clock starts.

    Building the larger string is allocator time, not pattern time: attributed to
    the 2n side alone it would read as quadratic growth.
    """
    n_input, double_input = unit * size, unit * size * 2
    with parked_collector():
        n_cost = fastest(lambda: run(n_input))
        double_cost = fastest(lambda: run(double_input))
    return n_cost, double_cost
