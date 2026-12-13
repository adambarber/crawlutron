"""Caps that must follow the host: browser pool, webhook width, worker pools.

A cap fixed in source promises a machine it will not run on; these prove the
width comes from the host, and that an out-of-range value is refused at the edge.
"""

from __future__ import annotations

import asyncio
import importlib
import re
from collections.abc import Callable, Iterator

import pytest

import crawlutron.runtime.pressure_sizing as rp
import crawlutron.runtime.resource_budget as rb
from crawlutron.config.settings import CrawlerSettings
from tests._resource_caps_harness import GIB, host, semaphore_width
from tests._walk_primitives import read_file_text
from tests.chokepoint_paths import REPO_ROOT

#: The browser RAM weight's declared bounds, pinned as literals: a test that
#: recomputed them from the module would agree with any mistake the module made.
_WEIGHT_FLOOR = 64 * 1024 * 1024
_WEIGHT_DEFAULT = 700 * 1024 * 1024
_WEIGHT_CAP = 4 * 1024 * 1024 * 1024

#: The operator docs that state a browser fleet size on a known host (#1925).
_FLEET_DOCS = ("README.md", ".env.example", "apps/service/Dockerfile")

#: The shared fleet sentence each copy must carry, with its two measured numbers.
_FLEET_PROBE = re.compile(
    r"Measured on a 64 GiB / 32-core host: (\d+) renderers with one worker, (\d+) each with four workers"
)

#: Single-number copies of the same fact, each with the memory size it describes.
_SINGLE_CLAIMS: tuple[tuple[str, re.Pattern[str], int], ...] = (
    ("README.md", re.compile(r"~(\d+) on 64 GiB / 32 cores"), 64 * GIB),
    ("README.md", re.compile(r"CPU-derived; (\d+) at 3 GiB"), 3 * GIB),
    (".env.example", re.compile(r"\b(\d+) instances at the compose file's 3g mem_limit"), 3 * GIB),
)


def _single_worker(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("CRAWLUTRON_BROWSER_POOL_SIZE", "")
    monkeypatch.setenv("CRAWLUTRON_WORKERS", "1")


@pytest.fixture
def browser_ram_weight(monkeypatch: pytest.MonkeyPatch) -> Iterator[Callable[[str], None]]:
    """Rebuild the import-time RAM weight from the environment; restore it after."""

    def apply(raw: str) -> None:
        monkeypatch.setenv("CRAWLUTRON_BROWSER_RAM_BYTES", raw)
        importlib.reload(rb)
        importlib.reload(rp)

    yield apply
    monkeypatch.delenv("CRAWLUTRON_BROWSER_RAM_BYTES", raising=False)
    importlib.reload(rb)
    importlib.reload(rp)


def test_a_zero_browser_ram_weight_is_refused_not_divided_by(
    browser_ram_weight: Callable[[str], None], caplog: pytest.LogCaptureFixture
) -> None:
    """Zero is not a legal weight: it divides the pool derivation by zero at startup."""
    with caplog.at_level("WARNING"):
        browser_ram_weight("0")
    assert CrawlerSettings().global_concurrency >= 1
    assert rb.BROWSER_RSS_BYTES == _WEIGHT_DEFAULT
    assert "browser_ram_budget_out_of_range" in caplog.text
    assert rb.derived_browser_pool_ceiling(8 * GIB, cpus=4.0) == 5


def test_a_negative_browser_ram_weight_is_refused_the_same_way(
    browser_ram_weight: Callable[[str], None], caplog: pytest.LogCaptureFixture
) -> None:
    """The same refusal from below: a negative weight is not a tighter budget."""
    with caplog.at_level("WARNING"):
        browser_ram_weight("-1")
    assert rb.BROWSER_RSS_BYTES == _WEIGHT_DEFAULT
    assert "browser_ram_budget_out_of_range" in caplog.text


def test_a_tiny_legal_weight_yields_a_cpu_bounded_fleet(
    browser_ram_weight: Callable[[str], None], monkeypatch: pytest.MonkeyPatch
) -> None:
    """The floor is legal and still cannot promise thousands of renderers."""
    browser_ram_weight(str(_WEIGHT_FLOOR))
    _single_worker(monkeypatch)
    host(monkeypatch, cpus=4.0, ram=8 * GIB)
    assert rb.BROWSER_RSS_BYTES == _WEIGHT_FLOOR
    assert rb.derived_browser_pool_ceiling(8 * GIB, cpus=4.0) == 8
    assert rp.derive_browser_pool_size(8 * GIB) == 8


def test_an_unset_weight_keeps_the_documented_default(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Unset is not zero: the default weight is the measured one."""
    monkeypatch.delenv("CRAWLUTRON_BROWSER_RAM_BYTES", raising=False)
    importlib.reload(rb)
    importlib.reload(rp)
    assert rb.BROWSER_RSS_BYTES == _WEIGHT_DEFAULT


def test_an_over_cap_browser_ram_weight_clamps_to_the_cap(
    browser_ram_weight: Callable[[str], None], caplog: pytest.LogCaptureFixture
) -> None:
    """A 5 GiB weight clamps DOWN to the 4 GiB cap: falling back to 700 MiB would
    derive a MORE permissive ceiling (5 renderers) than the cap allows (1)."""
    with caplog.at_level("WARNING"):
        browser_ram_weight(str(5 * GIB))
    assert rb.BROWSER_RSS_BYTES == _WEIGHT_CAP
    assert "browser_ram_budget_clamped" in caplog.text
    assert rb.derived_browser_pool_ceiling(8 * GIB, cpus=32.0) == 1


def test_the_browser_ram_weight_cap_is_inclusive(
    browser_ram_weight: Callable[[str], None], caplog: pytest.LogCaptureFixture
) -> None:
    """The 4 GiB ceiling has a test of its own: exactly at the cap is not over it."""
    with caplog.at_level("WARNING"):
        browser_ram_weight(str(_WEIGHT_CAP))
    assert rb.BROWSER_RSS_BYTES == _WEIGHT_CAP
    assert "browser_ram_budget_clamped" not in caplog.text
    assert rb.derived_browser_pool_ceiling(8 * GIB, cpus=32.0) == 1


def test_a_normal_weight_is_unchanged(browser_ram_weight: Callable[[str], None]) -> None:
    """A value inside the bounds passes through untouched."""
    browser_ram_weight("1048576000")
    assert rb.BROWSER_RSS_BYTES == 1048576000
    assert rb.derived_browser_pool_ceiling(8 * GIB, cpus=32.0) == 4


@pytest.mark.parametrize("raw", ["inf", "nan", "1e400"], ids=["inf", "nan", "overflow"])
def test_a_non_finite_weight_is_refused(browser_ram_weight: Callable[[str], None], raw: str) -> None:
    """An unrepresentable weight falls back rather than becoming a float in an int slot."""
    browser_ram_weight(raw)
    assert rb.BROWSER_RSS_BYTES == _WEIGHT_DEFAULT


def _prose(text: str) -> str:
    """A document's comment and quote markers stripped, its whitespace collapsed."""
    unmarked = " ".join(line.lstrip("#> \t") for line in text.splitlines())
    return " ".join(unmarked.split())


def _stated(doc: str, probe: re.Pattern[str]) -> tuple[tuple[int, ...], ...]:
    """Every copy of a numeric claim in this doc, as the numbers it states; empty when absent."""
    path = REPO_ROOT / doc
    if not path.is_file():
        return ()
    prose = _prose(read_file_text(path))
    return tuple(tuple(int(group) for group in match.groups()) for match in probe.finditer(prose))


def _fleet_size(monkeypatch: pytest.MonkeyPatch, workers: int, ram_bytes: int = 64 * GIB) -> int:
    """The per-process browser pool this host derives for this fleet size."""
    monkeypatch.delenv("CRAWLUTRON_BROWSER_POOL_SIZE", raising=False)
    monkeypatch.setenv("CRAWLUTRON_WORKERS", str(workers))
    return rp.derive_browser_pool_size(ram_bytes)


def test_the_operator_docs_state_the_derived_fleet_size(monkeypatch: pytest.MonkeyPatch) -> None:
    """Every copy of the fleet-size claim is the derivation, never the multiply story (#1925)."""
    host(monkeypatch, cpus=32.0, ram=64 * GIB)
    size_one, size_four = _fleet_size(monkeypatch, 1), _fleet_size(monkeypatch, 4)
    assert (size_one, size_four) == (46, 11)
    claims: list[tuple[str, re.Pattern[str], tuple[int, ...]]] = [
        (doc, _FLEET_PROBE, (size_one, size_four)) for doc in _FLEET_DOCS
    ]
    claims.extend((doc, probe, (_fleet_size(monkeypatch, 1, ram),)) for doc, probe, ram in _SINGLE_CLAIMS)
    wrong: list[str] = []
    for doc, probe, expected in claims:
        stated = _stated(doc, probe)
        if stated != (expected,):
            wrong.append(f"{doc} states {stated or 'no copy of'} the claim; the derivation says {expected}")
    assert not wrong, "operator docs disagree with derive_browser_pool_size():\n  " + "\n  ".join(wrong)


def test_a_big_host_grows_the_browser_pool_past_four(monkeypatch: pytest.MonkeyPatch) -> None:
    """64 GiB and 32 CPUs afford ~46 renderers; the old `min(size, 4)` refused them."""
    host(monkeypatch, cpus=32.0, ram=64 * GIB)
    _single_worker(monkeypatch)
    assert rp.derive_browser_pool_size(64 * GIB) == 46


def test_cpu_is_a_ceiling_not_only_ram(monkeypatch: pytest.MonkeyPatch) -> None:
    """Two cores cannot drive 46 renderers however much RAM is installed."""
    host(monkeypatch, cpus=2.0, ram=64 * GIB)
    _single_worker(monkeypatch)
    assert rp.derive_browser_pool_size(64 * GIB) == 4


def test_a_constrained_cgroup_shrinks_the_pool_to_the_floor(monkeypatch: pytest.MonkeyPatch) -> None:
    """Half a CPU on a 3 GiB limit drives one renderer: the floor, never zero."""
    host(monkeypatch, cpus=0.5, ram=3 * GIB)
    _single_worker(monkeypatch)
    assert rp.derive_browser_pool_size(3 * GIB) == 1


def test_an_undiscoverable_limit_still_yields_the_floor(monkeypatch: pytest.MonkeyPatch) -> None:
    """No cgroup limit is not a reason to refuse every render."""
    host(monkeypatch, cpus=8.0, ram=0)
    _single_worker(monkeypatch)
    assert rp.derive_browser_pool_size(0) == 1


def test_webhook_width_follows_the_concurrency_budget(monkeypatch: pytest.MonkeyPatch) -> None:
    """A budget of 8 background crawls on 32 cores runs 8, not the old fixed 4."""
    host(monkeypatch, cpus=32.0, ram=64 * GIB)
    assert rb.derived_webhook_concurrency(8) == 8


def test_webhook_width_is_bounded_by_the_cpu_allowance(monkeypatch: pytest.MonkeyPatch) -> None:
    """A 64-crawl budget on 4 cores parses 4 at a time."""
    host(monkeypatch, cpus=4.0, ram=64 * GIB)
    assert rb.derived_webhook_concurrency(64) == 4


def test_webhook_width_never_falls_below_one(monkeypatch: pytest.MonkeyPatch) -> None:
    """A constrained cgroup still drains every accepted 202, one at a time."""
    host(monkeypatch, cpus=0.5, ram=512 * 1024**2)
    assert rb.derived_webhook_concurrency(4) == 1


def test_the_default_concurrency_budget_is_derived(monkeypatch: pytest.MonkeyPatch) -> None:
    """The primitive itself cannot stay a fixed 4; its default is the RAM capacity."""
    host(monkeypatch, cpus=32.0, ram=64 * GIB)
    settings = CrawlerSettings.from_mapping({})
    assert settings.global_concurrency == rp.derived_global_concurrency()
    assert settings.global_concurrency > 4


def test_an_out_of_range_concurrency_is_refused_with_a_named_reason(
    caplog: pytest.LogCaptureFixture,
) -> None:
    """An absurd budget falls back to the derived one and says why, never clamps silently."""
    with caplog.at_level("WARNING"):
        settings = CrawlerSettings.from_mapping({"CRAWLUTRON_GLOBAL_CONCURRENCY": "1000000"})
    assert settings.global_concurrency == rp.derived_global_concurrency()
    assert "operator_global_concurrency_out_of_range" in caplog.text


def test_an_out_of_range_webhook_width_falls_back_to_the_derivation(
    monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    """The same refusal at the other edge: derive, warn, never queue at 10^6."""
    from crawlutron.service import async_crawl_runner as runner

    host(monkeypatch, cpus=32.0, ram=64 * GIB)
    monkeypatch.setenv("CRAWLUTRON_MAX_WEBHOOK_CONCURRENCY", "1000000")
    with caplog.at_level("WARNING"):
        width = semaphore_width(runner, CrawlerSettings.from_mapping({"CRAWLUTRON_GLOBAL_CONCURRENCY": "8"}))
    assert width == rb.derived_webhook_concurrency(8)
    assert "operator_webhook_concurrency_out_of_range" in caplog.text


def test_the_width_derivation_reads_the_host_once_per_unchanged_environment(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Two admissions under one environment pay for the sense and the decision once.

    Killer mutants: delete ``_CPU_ALLOWANCE`` (two sysfs reads) or ``_WIDTH_MEMO``
    (two knob validations); each counter below reds on its own mutant.
    """
    host(monkeypatch, cpus=4.0, ram=8 * GIB)
    monkeypatch.delenv("CRAWLUTRON_MAX_WEBHOOK_CONCURRENCY", raising=False)
    reads: list[float] = []

    def _sense() -> float:
        reads.append(4.0)
        return 4.0

    validated: list[str] = []
    real_get_env_int = rb.get_env_int

    def _counted(name: str, default: int, **kwargs) -> int:
        validated.append(name)
        return real_get_env_int(name, default, **kwargs)

    monkeypatch.setattr(rb, "read_cpu_quota", _sense)
    monkeypatch.setattr(rb, "get_env_int", _counted)
    assert (rb.webhook_crawl_width(8), rb.webhook_crawl_width(8)) == (4, 4)
    assert len(reads) == 1, f"the width derivation read the CPU allowance {len(reads)} times"
    assert len(validated) == 1, f"an unchanged environment re-decided the width {len(validated)} times"
    # A changed knob is a new decision: the memo must not mask the environment.
    monkeypatch.setenv("CRAWLUTRON_MAX_WEBHOOK_CONCURRENCY", "2")
    assert rb.webhook_crawl_width(8) == 2, "the memoized width ignored a changed knob"


def test_the_cpu_allowance_is_sensed_once_per_process(monkeypatch: pytest.MonkeyPatch) -> None:
    """The allowance is a process constant; a re-sense would make itself invisible.

    Killer mutant: delete the ``_CPU_ALLOWANCE`` memo -- the second call re-senses the
    quota and both the returned value and the captured count below red.
    """
    senses: list[float] = []

    def _quota() -> float:
        senses.append(4.0 if not senses else 2.0)
        return senses[-1]

    monkeypatch.setattr(rb, "read_cpu_quota", _quota)
    assert rb.available_cpus() == 4.0
    assert rb.available_cpus() == 4.0, "a mid-process re-sense changed the allowance"
    assert len(senses) == 1, f"the allowance was sensed {len(senses)} times in one process"


def test_a_second_live_loop_never_evicts_the_first_loops_holder(monkeypatch: pytest.MonkeyPatch) -> None:
    """Two live loops at one width own two semaphores; neither is rebuilt under the other.

    Killer mutant: key holders by width alone -- the second loop's request overwrites the
    map entry, and the first loop's next call hands back a freshly built semaphore.
    """
    from crawlutron.service import async_crawl_runner as runner

    host(monkeypatch, cpus=32.0, ram=64 * GIB)
    monkeypatch.delenv("CRAWLUTRON_MAX_WEBHOOK_CONCURRENCY", raising=False)
    narrow = CrawlerSettings.from_mapping({"CRAWLUTRON_GLOBAL_CONCURRENCY": "1"})

    async def _slot() -> asyncio.Semaphore:
        return runner.async_crawl_semaphore(narrow)

    first = asyncio.new_event_loop()
    second = asyncio.new_event_loop()
    try:
        first_slot = first.run_until_complete(_slot())
        second_slot = second.run_until_complete(_slot())
        assert second_slot is not first_slot, "two loops shared one width's semaphore"
        again = first.run_until_complete(_slot())
        assert again is first_slot, "another live loop's request evicted this loop's holder"
    finally:
        first.close()
        second.close()

    # A closed loop's holder can never wake a waiter: the next request on any loop prunes it.
    assert asyncio.run(_slot()) is not first_slot


def test_an_out_of_range_knob_warns_once_per_distinct_value(
    monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    """The refusal is logged once per value that earned it, not once per admission.

    Killer mutants: drop the memo -- the repeated value warns twice; key the memo
    without the knob text -- the SECOND distinct value stays silent, and its assertion reds.
    """
    host(monkeypatch, cpus=4.0, ram=8 * GIB)
    monkeypatch.setenv("CRAWLUTRON_MAX_WEBHOOK_CONCURRENCY", "1000000")
    with caplog.at_level("WARNING"):
        widths = (rb.webhook_crawl_width(8), rb.webhook_crawl_width(8))
    assert widths == (4, 4), f"the out-of-range knob produced widths {widths}"
    warnings = [r for r in caplog.records if "operator_webhook_concurrency_out_of_range" in r.getMessage()]
    assert len(warnings) == 1, f"one out-of-range value warned {len(warnings)} times"
    monkeypatch.setenv("CRAWLUTRON_MAX_WEBHOOK_CONCURRENCY", "2000000")
    with caplog.at_level("WARNING"):
        assert rb.webhook_crawl_width(8) == 4
    second = [r for r in caplog.records if "operator_webhook_concurrency_out_of_range" in r.getMessage()]
    assert len(second) == 2, f"a distinct out-of-range value never warned again ({len(second)} total)"


@pytest.mark.parametrize(
    ("cpus", "doc", "dns", "store"),
    [(32.0, 8, 32, 8), (4.0, 8, 16, 4), (0.5, 2, 4, 2)],
    ids=["big-host", "four-cores", "half-a-core"],
)
def test_worker_pools_follow_the_cpu_allowance(cpus: float, doc: int, dns: int, store: int) -> None:
    """One CPU allowance, three pools, each with its documented floor and ceiling."""
    assert rb.document_extraction_concurrency(cpus=cpus) == doc
    assert rb.dns_worker_count(cpus=cpus) == dns
    assert rb.store_worker_count(cpus=cpus) == store
