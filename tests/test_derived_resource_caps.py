"""Caps that must follow the host: browser pool, webhook width, worker pools.

A cap fixed in source promises a machine it will not run on; these prove the
width comes from the host, and that an out-of-range value is refused at the edge.
"""

from __future__ import annotations

import asyncio
import importlib
import re
import types
from collections.abc import Callable, Iterator
from dataclasses import dataclass

import pytest

import crawlutron.runtime.pressure_sizing as rp
import crawlutron.runtime.resource_budget as rb
from crawlutron.config.settings import CrawlerSettings
from tests._walk_primitives import read_file_text
from tests.chokepoint_paths import REPO_ROOT

_GIB = 1024**3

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
    ("README.md", re.compile(r"~(\d+) on 64 GiB / 32 cores"), 64 * _GIB),
    ("README.md", re.compile(r"CPU-derived; (\d+) at 3 GiB"), 3 * _GIB),
    (".env.example", re.compile(r"\b(\d+) instances at the compose file's 3g mem_limit"), 3 * _GIB),
)


@dataclass
class _FakeStats:
    """The two-field memory reading the sizing seam needs."""

    total_bytes: int


def _host(monkeypatch: pytest.MonkeyPatch, *, cpus: float, ram: int) -> None:
    """Pin the two senses the sizing reads: the CPU allowance and the RAM limit."""
    monkeypatch.setattr(rb, "read_cpu_quota", lambda: cpus)
    for module in (rp, rb):
        monkeypatch.setattr(module, "read_memory_stats", lambda: _FakeStats(ram))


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
    assert rb.derived_browser_pool_ceiling(8 * _GIB, cpus=4.0) == 5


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
    _host(monkeypatch, cpus=4.0, ram=8 * _GIB)
    assert rb.BROWSER_RSS_BYTES == _WEIGHT_FLOOR
    assert rb.derived_browser_pool_ceiling(8 * _GIB, cpus=4.0) == 8
    assert rp.derive_browser_pool_size(8 * _GIB) == 8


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
        browser_ram_weight(str(5 * _GIB))
    assert rb.BROWSER_RSS_BYTES == _WEIGHT_CAP
    assert "browser_ram_budget_clamped" in caplog.text
    assert rb.derived_browser_pool_ceiling(8 * _GIB, cpus=32.0) == 1


def test_the_browser_ram_weight_cap_is_inclusive(
    browser_ram_weight: Callable[[str], None], caplog: pytest.LogCaptureFixture
) -> None:
    """The 4 GiB ceiling has a test of its own: exactly at the cap is not over it."""
    with caplog.at_level("WARNING"):
        browser_ram_weight(str(_WEIGHT_CAP))
    assert rb.BROWSER_RSS_BYTES == _WEIGHT_CAP
    assert "browser_ram_budget_clamped" not in caplog.text
    assert rb.derived_browser_pool_ceiling(8 * _GIB, cpus=32.0) == 1


def test_a_normal_weight_is_unchanged(browser_ram_weight: Callable[[str], None]) -> None:
    """A value inside the bounds passes through untouched."""
    browser_ram_weight("1048576000")
    assert rb.BROWSER_RSS_BYTES == 1048576000
    assert rb.derived_browser_pool_ceiling(8 * _GIB, cpus=32.0) == 4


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


def _fleet_size(monkeypatch: pytest.MonkeyPatch, workers: int, ram_bytes: int = 64 * _GIB) -> int:
    """The per-process browser pool this host derives for this fleet size."""
    monkeypatch.delenv("CRAWLUTRON_BROWSER_POOL_SIZE", raising=False)
    monkeypatch.setenv("CRAWLUTRON_WORKERS", str(workers))
    return rp.derive_browser_pool_size(ram_bytes)


def test_the_operator_docs_state_the_derived_fleet_size(monkeypatch: pytest.MonkeyPatch) -> None:
    """Every copy of the fleet-size claim is the derivation, never the multiply story (#1925)."""
    _host(monkeypatch, cpus=32.0, ram=64 * _GIB)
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
    _host(monkeypatch, cpus=32.0, ram=64 * _GIB)
    _single_worker(monkeypatch)
    assert rp.derive_browser_pool_size(64 * _GIB) == 46


def test_cpu_is_a_ceiling_not_only_ram(monkeypatch: pytest.MonkeyPatch) -> None:
    """Two cores cannot drive 46 renderers however much RAM is installed."""
    _host(monkeypatch, cpus=2.0, ram=64 * _GIB)
    _single_worker(monkeypatch)
    assert rp.derive_browser_pool_size(64 * _GIB) == 4


def test_a_constrained_cgroup_shrinks_the_pool_to_the_floor(monkeypatch: pytest.MonkeyPatch) -> None:
    """Half a CPU on a 3 GiB limit drives one renderer: the floor, never zero."""
    _host(monkeypatch, cpus=0.5, ram=3 * _GIB)
    _single_worker(monkeypatch)
    assert rp.derive_browser_pool_size(3 * _GIB) == 1


def test_an_undiscoverable_limit_still_yields_the_floor(monkeypatch: pytest.MonkeyPatch) -> None:
    """No cgroup limit is not a reason to refuse every render."""
    _host(monkeypatch, cpus=8.0, ram=0)
    _single_worker(monkeypatch)
    assert rp.derive_browser_pool_size(0) == 1


def test_webhook_width_follows_the_concurrency_budget(monkeypatch: pytest.MonkeyPatch) -> None:
    """A budget of 8 background crawls on 32 cores runs 8, not the old fixed 4."""
    _host(monkeypatch, cpus=32.0, ram=64 * _GIB)
    assert rb.derived_webhook_concurrency(8) == 8


def test_webhook_width_is_bounded_by_the_cpu_allowance(monkeypatch: pytest.MonkeyPatch) -> None:
    """A 64-crawl budget on 4 cores parses 4 at a time."""
    _host(monkeypatch, cpus=4.0, ram=64 * _GIB)
    assert rb.derived_webhook_concurrency(64) == 4


def test_webhook_width_never_falls_below_one(monkeypatch: pytest.MonkeyPatch) -> None:
    """A constrained cgroup still drains every accepted 202, one at a time."""
    _host(monkeypatch, cpus=0.5, ram=512 * 1024**2)
    assert rb.derived_webhook_concurrency(4) == 1


async def _drained_width(semaphore: asyncio.Semaphore) -> int:
    """The width a live semaphore admits, read through public acquire/locked."""
    taken = 0
    while not semaphore.locked():
        await semaphore.acquire()
        taken += 1
    return taken


def _semaphore_width(runner: types.ModuleType, settings: CrawlerSettings | None = None) -> int:
    """The width the live semaphore was built at, read through public acquire/locked."""

    async def _read() -> int:
        return await _drained_width(runner.async_crawl_semaphore(settings))

    return asyncio.run(_read())


def test_the_async_crawl_semaphore_uses_the_derived_width(monkeypatch: pytest.MonkeyPatch) -> None:
    """The width must reach the live semaphore, not only the helper."""
    from crawlutron.service import async_crawl_runner as runner

    _host(monkeypatch, cpus=32.0, ram=64 * _GIB)
    monkeypatch.delenv("CRAWLUTRON_MAX_WEBHOOK_CONCURRENCY", raising=False)
    monkeypatch.setattr(runner, "get_cached_settings", lambda: types.SimpleNamespace(global_concurrency=8))
    assert _semaphore_width(runner) == rb.derived_webhook_concurrency(8) == 8


def test_an_explicit_webhook_width_still_wins(monkeypatch: pytest.MonkeyPatch) -> None:
    """The escape hatch overrides the derivation, as documented."""
    from crawlutron.service import async_crawl_runner as runner

    _host(monkeypatch, cpus=32.0, ram=64 * _GIB)
    monkeypatch.setenv("CRAWLUTRON_MAX_WEBHOOK_CONCURRENCY", "2")
    assert _semaphore_width(runner) == 2


def test_a_held_settings_object_decides_the_semaphore_width(monkeypatch: pytest.MonkeyPatch) -> None:
    """On ONE loop, a caller-held settings object rebuilds the holder at its own
    width: the cached settings are only the fallback for a caller that has none."""
    from crawlutron.service import async_crawl_runner as runner

    _host(monkeypatch, cpus=32.0, ram=64 * _GIB)
    monkeypatch.delenv("CRAWLUTRON_MAX_WEBHOOK_CONCURRENCY", raising=False)
    monkeypatch.setattr(runner, "get_cached_settings", lambda: types.SimpleNamespace(global_concurrency=1))
    held = CrawlerSettings.from_mapping({"CRAWLUTRON_GLOBAL_CONCURRENCY": "8"})

    async def _widths_on_one_loop() -> tuple[int, int]:
        cached = runner.async_crawl_semaphore()
        from_held = runner.async_crawl_semaphore(held)
        return await _drained_width(cached), await _drained_width(from_held)

    cached_width, held_width = asyncio.run(_widths_on_one_loop())
    assert cached_width == 1
    assert held_width == rb.derived_webhook_concurrency(8) == 8


def test_two_widths_on_one_loop_never_over_admit_or_strand_a_waiter(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Each width owns its semaphore: the other width's arrival rebuilds nothing.

    Killer mutant: one holder rebuilt on a width change -- the second width abandons
    the first semaphore, a held permit is lost from the count and the waiter strands.
    """
    from crawlutron.service import async_crawl_runner as runner

    _host(monkeypatch, cpus=32.0, ram=64 * _GIB)
    monkeypatch.delenv("CRAWLUTRON_MAX_WEBHOOK_CONCURRENCY", raising=False)
    narrow = CrawlerSettings.from_mapping({"CRAWLUTRON_GLOBAL_CONCURRENCY": "1"})
    wide = CrawlerSettings.from_mapping({"CRAWLUTRON_GLOBAL_CONCURRENCY": "4"})

    async def _two_widths() -> None:
        narrow_slot = runner.async_crawl_semaphore(narrow)
        await narrow_slot.acquire()
        waiter = asyncio.gather(narrow_slot.acquire())
        await asyncio.sleep(0)
        assert not waiter.done(), "the narrowed width admitted two before any release"
        assert await _drained_width(runner.async_crawl_semaphore(wide)) == 4
        same = runner.async_crawl_semaphore(narrow)
        assert same is narrow_slot, "a width change abandoned the semaphore its waiter queued on"
        in_flight = 1 + await _drained_width(same)
        assert in_flight == 1, f"two widths on one loop admitted {in_flight} at width 1"
        narrow_slot.release()
        assert await waiter == [True], "the width's own release did not wake the waiter on its semaphore"

    asyncio.run(_two_widths())


def test_the_crawl_slot_hands_the_crawl_settings_to_the_semaphore(monkeypatch: pytest.MonkeyPatch) -> None:
    """The runner's slot door forwards the crawl's own settings, so a DI-injected
    width reaches admission instead of the process cache's stale one."""
    from crawlutron.models.crawl_request import CrawlRequest
    from crawlutron.service import async_crawl_runner as runner

    seen: list[object] = []

    def _spy(crawl_settings=None) -> asyncio.Semaphore:
        seen.append(crawl_settings)
        return asyncio.Semaphore(1)

    monkeypatch.setattr(runner, "async_crawl_semaphore", _spy)
    held = CrawlerSettings.from_mapping({"CRAWLUTRON_GLOBAL_CONCURRENCY": "8"})

    async def _take() -> int:
        async with runner.acquire_crawl_slot(CrawlRequest(url="http://probe.example/"), held) as slot:
            assert await _drained_width(slot) == 0, "the door did not hold the one permit for its body"
        return await _drained_width(slot)

    available = asyncio.run(_take())
    assert seen == [held], "the slot door ignored the crawl's held settings"
    assert seen[0] is held, f"a look-alike settings object reached the semaphore: {seen[0]!r}"
    assert available == 1, f"the slot door leaked the permit it acquired: {available} of 1 left"


def test_the_default_concurrency_budget_is_derived(monkeypatch: pytest.MonkeyPatch) -> None:
    """The primitive itself cannot stay a fixed 4; its default is the RAM capacity."""
    _host(monkeypatch, cpus=32.0, ram=64 * _GIB)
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

    _host(monkeypatch, cpus=32.0, ram=64 * _GIB)
    monkeypatch.setattr(runner, "get_cached_settings", lambda: types.SimpleNamespace(global_concurrency=8))
    monkeypatch.setenv("CRAWLUTRON_MAX_WEBHOOK_CONCURRENCY", "1000000")
    with caplog.at_level("WARNING"):
        width = _semaphore_width(runner, CrawlerSettings.from_mapping({"CRAWLUTRON_GLOBAL_CONCURRENCY": "8"}))
    assert width == rb.derived_webhook_concurrency(8)
    assert "operator_webhook_concurrency_out_of_range" in caplog.text


def test_the_width_derivation_reads_the_host_once_per_unchanged_environment(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Two admissions under one environment pay for the CPU sense once, not twice.

    Killer mutant: drop the memo -- every crawl admission does a sysfs read on the loop.
    """
    _host(monkeypatch, cpus=4.0, ram=8 * _GIB)
    monkeypatch.delenv("CRAWLUTRON_MAX_WEBHOOK_CONCURRENCY", raising=False)
    reads: list[float] = []

    def _sense() -> float:
        reads.append(4.0)
        return 4.0

    monkeypatch.setattr(rb, "read_cpu_quota", _sense)
    assert (rb.webhook_crawl_width(8), rb.webhook_crawl_width(8)) == (4, 4)
    assert len(reads) == 1, f"the width derivation read the CPU allowance {len(reads)} times"
    # A changed knob is a new decision: the memo must not mask the environment.
    monkeypatch.setenv("CRAWLUTRON_MAX_WEBHOOK_CONCURRENCY", "2")
    assert rb.webhook_crawl_width(8) == 2, "the memoized width ignored a changed knob"


def test_an_out_of_range_knob_warns_once_per_distinct_value(
    monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    """The refusal is logged for the value that earned it, not once per admission.

    Killer mutant: drop the memo -- the second admission re-validates a million and
    warns again, and the single-warning assertion below reds.
    """
    _host(monkeypatch, cpus=4.0, ram=8 * _GIB)
    monkeypatch.setenv("CRAWLUTRON_MAX_WEBHOOK_CONCURRENCY", "1000000")
    with caplog.at_level("WARNING"):
        widths = (rb.webhook_crawl_width(8), rb.webhook_crawl_width(8))
    assert widths == (4, 4), f"the out-of-range knob produced widths {widths}"
    warnings = [r for r in caplog.records if "operator_webhook_concurrency_out_of_range" in r.getMessage()]
    assert len(warnings) == 1, f"one out-of-range value warned {len(warnings)} times"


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
