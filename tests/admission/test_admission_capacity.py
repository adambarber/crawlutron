"""Discovered links commit in order and stop at remaining capacity."""

from collections import deque

import pytest

from crawlutron.admission.admission import JobAdmissionContext
from crawlutron.admission.policy import PolicyTier, read_policy
from crawlutron.config.settings import CrawlerSettings
from crawlutron.models.crawl_policy import CrawlPolicy
from crawlutron.vocabulary.limits import MAX_FRONTIER_ENTRIES
from safe_url.normalized_url import NormalizedUrl
from tests._admission_doubles import no_crawl_delay as _no_crawl_delay
from tests._policy_factories import admit, canonical


class TestADeniedHostScopeRefusesTheJob:
    """A denied-host scope refuses the job; never degrades to unscoped."""

    def test_a_denied_host_scope_raises_host_denied(self, monkeypatch):
        monkeypatch.setenv("CRAWLUTRON_DENIED_HOSTS", "denied.test")
        policy = CrawlPolicy(scope="https://denied.test/")
        settings = CrawlerSettings.from_mapping(None)
        with pytest.raises(ValueError, match="host_denied"):
            JobAdmissionContext.create(policy, PolicyTier.model_defaults(), settings)

    @pytest.mark.parametrize("scope", ["://not-a-url/", "ftp://example.com/"])
    def test_a_scope_the_model_cannot_admit_is_still_refused_at_the_door(self, scope):
        """The model refuses these at the boundary, so a policy carrying one reaches the
        door through the read edge on every job load (or a ``model_construct`` bypass);
        the door still refuses it, never degrading to unscoped."""
        policy = CrawlPolicy.model_construct(scope=scope)
        settings = CrawlerSettings.from_mapping({})
        with pytest.raises(ValueError, match="unsupported_scheme"):
            JobAdmissionContext.create(policy, PolicyTier.model_defaults(), settings)

    @pytest.mark.parametrize("scope", ["ftp://example.com/", "example.com", "://not-a-url/"])
    def test_a_stored_scope_the_model_refuses_is_refused_at_the_door(self, scope):
        """The load path builds the policy with the read edge, so this is the shape a
        stored row actually reaches the door in. Repairing the scope to ``None`` here
        measured as an unrestricted crawl: the door accepted it and crawled the world."""
        stored = read_policy({"scope": scope})
        with pytest.raises(ValueError, match="unsupported_scheme"):
            JobAdmissionContext.create(stored, PolicyTier.model_defaults(), CrawlerSettings.from_mapping({}))

    def test_a_valid_allowed_host_scope_still_scopes(self):
        policy = CrawlPolicy(scope="https://example.test/")
        settings = CrawlerSettings.from_mapping({})
        context = JobAdmissionContext.create(policy, PolicyTier.model_defaults(), settings)
        assert context.scope is not None
        assert context.scope.host == "example.test"


async def test_discovered_link_delay_commits_in_order_and_breaks_at_cap():
    events: list[tuple[str, ...] | tuple[str, str, float]] = []
    links = [
        "https://example.test/first",
        "https://example.test/over-cap",
        "https://example.test/not-processed",
    ]

    async def allows(url: NormalizedUrl) -> bool:
        events.append(("robots", url.raw))
        return True

    async def crawl_delay(url: NormalizedUrl) -> float:
        events.append(("delay", url.raw))
        return 1.5

    def commit(domain: str, delay: float) -> None:
        events.append(("commit", domain, delay))

    frontier: list[NormalizedUrl] = []
    outcome = await admit(
        links,
        frontier=frontier,
        max_pages=1,
        robots_allows=allows,
        robots_crawl_delay=crawl_delay,
        commit_crawl_delay=commit,
    )

    assert outcome.accepted == 1
    assert outcome.cap_blocked is True
    assert [url.raw for url in frontier] == ["https://example.test/first"]
    assert [event for event in events if event[0] == "delay"] == [
        ("delay", "https://example.test/first"),
        ("delay", "https://example.test/over-cap"),
    ]
    assert [event for event in events if event[0] == "commit"] == [
        ("commit", "example.test", 1.5),
        ("commit", "example.test", 1.5),
    ]
    assert not any(event == ("robots", "https://example.test/not-processed") for event in events)


async def test_duplicate_canonical_spellings_do_not_consume_capacity():
    # #520: the slash variant is distinct path text and consumes capacity; the
    # tracking-param variant is the same value and does not.
    frontier: list[NormalizedUrl] = []
    outcome = await admit(
        [
            "https://example.test/child?utm_source=one",
            "https://example.test/child",
            "https://example.test/child/",
            "https://example.test/other",
            "https://example.test/third",
        ],
        frontier=frontier,
        max_pages=3,
        respect_robots=False,
    )

    assert outcome.accepted == 3
    assert [url.raw for url in frontier] == [
        "https://example.test/child",
        "https://example.test/child/",
        "https://example.test/other",
    ]
    assert outcome.cap_blocked is True


async def test_admission_robots_work_stops_at_remaining_capacity():
    calls: list[str] = []

    async def allows(url: NormalizedUrl) -> bool:
        calls.append(url.raw)
        return True

    frontier: list[NormalizedUrl] = []
    outcome = await admit(
        [f"https://example.test/page-{index}" for index in range(100)],
        frontier=frontier,
        max_pages=1,
        known={canonical("https://example.test/root")},
        robots_allows=allows,
        robots_crawl_delay=_no_crawl_delay,
    )

    assert calls == ["https://example.test/page-0"]
    assert outcome.accepted == 0
    assert outcome.cap_blocked is True


async def test_known_is_read_only_and_known_delta_threads_the_occupied_set():
    """The caller's ``known`` set is never mutated in place (#159); the pass returns
    the DELTA it reserved (#519), so a caller threads the occupied set by unioning
    it instead of re-deriving it from scratch each batch."""
    owned = {canonical("https://example.test/root")}
    known_snapshot = frozenset(owned)
    frontier: list[NormalizedUrl] = []
    outcome = await admit(
        [
            "https://example.test/child",
            "https://example.test/other",
            "https://example.test/child",
        ],
        frontier=frontier,
        max_pages=3,
        known=owned,
        respect_robots=False,
    )

    # The set the caller handed in is untouched: dedupe and reserve live on the
    # admission run's own added-set, and the caller stays the owner.
    assert owned == set(known_snapshot)
    # The returned delta is exactly what this pass added, so unioning it threads
    # the occupied set rather than re-scanning the whole job state.
    assert outcome.known_delta == frozenset(
        {
            canonical("https://example.test/child"),
            canonical("https://example.test/other"),
        }
    )


async def _robots_all_admit(_url: NormalizedUrl) -> bool:
    return True


async def _delay_15(_url: NormalizedUrl) -> float | None:
    return 1.5


async def test_crawl_delay_commits_the_canonical_scheduler_key_not_the_bare_host():
    """#456: the delay commit keys the scheduler's registrable-site map, so a
    ``www``-hosted link's floor is the one ``current_delay`` actually reads."""
    committed: list[tuple[str, float]] = []
    frontier: list[NormalizedUrl] = []
    outcome = await admit(
        ["https://www.example.test/child"],
        frontier=frontier,
        robots_crawl_delay=_delay_15,
        robots_allows=_robots_all_admit,
        commit_crawl_delay=lambda domain, delay: committed.append((domain, delay)),
    )

    assert outcome.accepted == 1
    assert committed == [("example.test", 1.5)], (
        f"the delay committed under {committed!r}, not the canonical scheduler "
        f"key the scheduler's readers use (#456)"
    )


async def test_candidate_duplicated_during_the_crawl_delay_await_is_counted():
    """#522: the re-check after the crawl-delay await must COUNT its drop.

    A twin whose identity lands in ``known`` while the check is in flight was
    dropped silently -- ``duplicates_skipped`` lied by one."""
    known: set[NormalizedUrl] = set()
    checked: list[int] = []

    async def allows(url: NormalizedUrl) -> bool:
        return True

    async def crawl_delay(url: NormalizedUrl) -> float | None:
        checked.append(1)
        # Another writer lands the identity while this check is in flight.
        if len(checked) == 1:
            known.add(canonical("https://example.test/twin"))
        return None

    frontier: list[NormalizedUrl] = []
    outcome = await admit(
        ["https://example.test/twin", "https://example.test/twin"],
        frontier=frontier,
        known=known,
        robots_allows=allows,
        robots_crawl_delay=crawl_delay,
        respect_robots=True,
    )

    assert outcome.accepted == 0
    assert outcome.duplicates_skipped == 2, (
        "the post-await re-check dropped its duplicate without counting it"
    )


async def test_a_pre_known_duplicate_is_counted_not_silently_dropped():
    """#594: a candidate whose identity is already in ``known`` must land in
    duplicates_skipped; the stream used to drop it without counting."""
    known = {canonical("https://example.test/seen")}
    frontier: list[NormalizedUrl] = []
    outcome = await admit(
        ["https://example.test/seen"],
        frontier=frontier,
        known=known,
        respect_robots=False,
    )

    assert outcome.accepted == 0
    assert outcome.duplicates_skipped == 1, (
        "a pre-known duplicate was dropped silently; duplicates_skipped underreports"
    )
    assert outcome.known_delta == frozenset()


async def test_frontier_ceiling_stops_discovery_at_sentinel_reports_cap_truncated():
    """max_pages=0 (unbounded sentinel) still bounds the frontier: discoveries
    past MAX_FRONTIER_ENTRIES are refused and cap_truncated is set."""
    links = [f"https://example.test/page-{i}" for i in range(MAX_FRONTIER_ENTRIES + 5)]
    frontier: deque[NormalizedUrl] = deque()
    outcome = await admit(
        links,
        frontier=frontier,
        max_pages=0,
        respect_robots=False,
        source_depth=0,
        max_depth=1,
    )
    assert outcome.cap_truncated is True
    assert len(frontier) == MAX_FRONTIER_ENTRIES
    assert outcome.accepted == MAX_FRONTIER_ENTRIES
