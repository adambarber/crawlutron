"""Page budgets, policy derivation and requeue overcommit fail closed."""

from types import SimpleNamespace
from unittest.mock import patch

import pytest

from crawlutron.admission.admission import requeue_admitted_pages
from crawlutron.admission.payload_helpers import payload_policy
from crawlutron.admission.policy import DEFAULT_MAX_PAGES, PolicyTier, read_policy, validate_wire_policy
from crawlutron.models.crawl_policy import CrawlPolicy
from crawlutron.models.crawl_request import CrawlRequest
from crawlutron.runtime.pressure_sizing import (
    TaskRamBudget,
    build_admission_policy,
)
from crawlutron.storage.job_store import FrontierEntry
from crawlutron.storage.job_store_collections import OrderedUrlSet
from crawlutron.storage.job_store_state import CrawlJobState
from safe_url.host_policy import HostPolicy as _HostPolicy
from safe_url.normalized_url import NormalizedUrl
from tests._admission_doubles import no_crawl_delay as _no_crawl_delay
from tests._fetcher_factories import crawled_results
from tests._policy_factories import admit, canonical, crawl_policy


@pytest.mark.parametrize(
    ("limits", "expected"),
    [({}, 100), ({"max_pages": 0}, 0), ({"max_pages": 7}, 7)],
    ids=["default-is-bounded-not-unlimited", "stated-zero-is-unbounded", "positive-preserved"],
)
async def test_payload_max_pages_resolves_one_way_per_shape(limits, expected):
    request = CrawlRequest.model_validate({"url": "http://example.com/", "policy": {"limits": limits}})
    policy = payload_policy(request, PolicyTier.model_defaults())
    assert policy.limits.max_pages == expected


async def test_max_pages_above_upper_bound_is_rejected_not_clamped():
    # The model declares le=2000.
    with pytest.raises(ValueError, match="invalid_policy_limits"):
        validate_wire_policy({"limits": {"max_pages": 99999}}, PolicyTier.model_defaults())


async def test_a_negative_max_pages_is_refused_at_the_wire_edge():
    """A stated negative is corrupt, not an omitted cap: the wire edge must 422
    rather than rewrite it to the bounded default (the permissive repair this ticket kills)."""
    with pytest.raises(ValueError, match="invalid_policy_limits"):
        validate_wire_policy({"limits": {"max_pages": -1}}, PolicyTier.model_defaults())


def test_a_dumped_request_keeps_its_effective_limits():
    """The engine re-validates a Mapping; a faithful (unset-excluded) dump must keep
    the caller's omission and a stated zero exactly as the typed model resolves them."""
    tier = PolicyTier.model_defaults()
    omitted = CrawlRequest.model_validate(
        {"url": "http://example.com/", "policy": {"limits": {"max_depth": 1}}}
    )
    revalidated = CrawlRequest.model_validate(omitted.model_dump(exclude_unset=True))
    expected = payload_policy(omitted, tier).limits.max_pages
    assert payload_policy(revalidated, tier).limits.max_pages == expected == DEFAULT_MAX_PAGES
    stated_zero = CrawlRequest.model_validate(
        {"url": "http://example.com/", "policy": {"limits": {"max_pages": 0}}}
    )
    round_tripped_zero = CrawlRequest.model_validate(stated_zero.model_dump(exclude_unset=True))
    assert payload_policy(round_tripped_zero, tier).limits.max_pages == 0


@pytest.mark.parametrize(
    ("limit", "ok"),
    [(2000, True), (2001, False)],
    ids=["at-the-ceiling", "one-past-the-ceiling"],
)
async def test_max_pages_ceiling_value_is_exactly_2000(limit, ok):
    """#158's spill ceiling: 2000 is the largest admitted set load_ordered reassembles."""
    if ok:
        request = CrawlRequest.model_validate(
            {"url": "http://example.com/", "policy": {"limits": {"max_pages": limit}}}
        )
        policy = payload_policy(request, PolicyTier.model_defaults())
        assert policy.limits.max_pages == limit
    else:
        with pytest.raises(ValueError, match="invalid_policy_limits"):
            validate_wire_policy({"limits": {"max_pages": limit}}, PolicyTier.model_defaults())


async def test_max_pages_infinity_is_rejected_not_a_500():
    # #533: JSON accepts Infinity, and int(float("inf")) raises OverflowError,
    # which escaped the wire edge as an unhandled 500 instead of the 422 envelope.
    with pytest.raises(ValueError, match="invalid_policy_limits"):
        validate_wire_policy({"limits": {"max_pages": float("inf")}}, PolicyTier.model_defaults())


def _wide_site() -> dict[str, tuple[int, str, str]]:
    """Root linking 150 leaf pages: 151 reachable at max_depth=1."""
    pages = {
        "/": (200, "<html>" + "".join(f'<a href="/c{i}">c</a>' for i in range(150)) + "</html>", "text/html"),
    }
    for i in range(150):
        pages[f"/c{i}"] = (200, f"<html>child {i}</html>", "text/html")
    return pages


async def test_an_omitted_max_pages_is_bounded_at_the_engine():
    # An omitted cap takes DEFAULT_MAX_PAGES=100; it must not crawl all 151 reachable pages.
    results = (await crawled_results(_wide_site(), limits={"max_depth": 1, "max_discovered_links": 1000}))[
        "results"
    ]
    assert len(results) == 100


async def test_a_stated_zero_max_pages_is_unbounded_at_the_engine():
    # 0 is the model's no-cap sentinel end to end: a stated 0 crawls every reachable page.
    results = (
        await crawled_results(
            _wide_site(), limits={"max_depth": 1, "max_pages": 0, "max_discovered_links": 1000}
        )
    )["results"]
    assert len(results) == 151


def _policy(limit=3 * 1024 * 1024 * 1024, pool_size=2, max_concurrent_pages=3, doc_workers=2):
    return build_admission_policy(
        limit,
        pool_size=pool_size,
        max_concurrent_pages=max_concurrent_pages,
        budget=TaskRamBudget(doc_workers=doc_workers),
    )


def _unreserved_bytes(policy) -> int:
    """The 3 GiB limit minus the reserves that are already spent.

    Reserves are RAM a consumer holds for the process's life, not RAM a request
    borrows; the HTTP ceiling sizes from what is left -- the arithmetic IS here.
    """
    return (3 * 1024 * 1024 * 1024) - policy.browser_pool_reserve_bytes - policy.doc_pool_reserve_bytes


class TestPolicyDerivation:
    def test_browser_pool_reserve_subtracted_from_limit(self):
        # 3 GiB limit, 2 browsers * 700 MiB reserve and the default doc pool, -> HTTP ceiling from the
        # remainder.
        p = _policy()
        weights = TaskRamBudget()
        assert p.browser_pool_reserve_bytes == 2 * weights.browser_task_bytes
        assert p.doc_pool_reserve_bytes == 2 * weights.doc_task_bytes
        assert p.max_http_concurrency == max(1, _unreserved_bytes(p) // weights.http_task_bytes)
        # Browser tier is capped at pool_size * max_concurrent_pages
        assert p.max_browser_concurrency == 2 * 3

    def test_http_ceiling_capped_at_hard_max(self):
        huge = build_admission_policy(1024 * 1024 * 1024 * 1024, pool_size=2, max_concurrent_pages=3)
        assert huge.max_http_concurrency <= 512

    def test_smaller_limit_yields_smaller_http_ceiling(self):
        small = _policy(limit=1024 * 1024 * 1024)  # 1 GiB
        big = _policy(limit=3 * 1024 * 1024 * 1024)
        assert small.max_http_concurrency < big.max_http_concurrency

    def test_doc_pool_reserve_subtracted_from_limit(self):
        # The persistent markitdown workers are a fixed RAM consumer exactly like the browser pool: each
        # imports markitdown + the PDF/Office parsers once and stays alive.
        p = _policy(doc_workers=2)
        assert p.doc_pool_reserve_bytes == 2 * TaskRamBudget().doc_task_bytes
        assert p.max_http_concurrency == max(1, _unreserved_bytes(p) // TaskRamBudget().http_task_bytes)

    def test_doc_pool_reserve_lowers_the_http_ceiling(self):
        # The reserve must actually bite: admitting with doc workers must admit strictly fewer concurrent HTTP
        # tasks than without them.
        without = _policy(doc_workers=0)
        with_docs = _policy(doc_workers=2)
        assert with_docs.max_http_concurrency < without.max_http_concurrency

    def test_default_policy_reserves_the_default_doc_pool(self):
        # Default_admission_policy is the conservative fallback (3 GiB box); it must reserve the default doc
        # worker count, not zero.
        policy = build_admission_policy(
            3 * 1024 * 1024 * 1024,
            pool_size=2,
            max_concurrent_pages=3,
            budget=TaskRamBudget(doc_workers=2),
        )
        assert policy.doc_pool_reserve_bytes == 2 * TaskRamBudget().doc_task_bytes


class TestHTTPTaskRamEstimate:
    """The per-HTTP-task estimate must cover a max-length body plus HTML
    parser working state, or admission over-grants and the box swaps."""

    def test_default_covers_a_max_body_plus_parse_state(self):
        # A 10 MiB body plus the HTML parser working set is 40+ MiB in practice.
        assert TaskRamBudget().http_task_bytes >= 48 * 1024 * 1024

    def test_http_ceiling_uses_the_same_bytes_as_admission(self):
        # Zero drift: the pool ceiling and the admission policy divide by the same per-task estimate, whatever
        # the default is.
        p = _policy()
        free = (3 * 1024 * 1024 * 1024) - p.browser_pool_reserve_bytes - p.doc_pool_reserve_bytes
        assert p.max_http_concurrency == max(1, free // TaskRamBudget().http_task_bytes)

    def test_the_3gib_default_still_admits_a_working_floor(self):
        # The minimal-deployment default (3 GiB, 2 browsers) must still admit enough concurrent HTTP fetches
        # for hundreds of pages per minute.
        p = _policy()
        assert p.max_http_concurrency >= 16


async def _allowed() -> bool:
    return True


def _requeue_job(
    *, policy: CrawlPolicy | None = None, tier: PolicyTier | None = None, visited=()
) -> CrawlJobState:
    """The slice of a job state the requeue path reads, as a real CrawlJobState;
    a hand-rolled double drifted the moment the path read one more field."""
    job = CrawlJobState(job_id="job-requeue")
    if policy is not None:
        job.policy = policy
    if tier is not None:
        job.tier = tier
    job.visited = OrderedUrlSet(visited)
    return job


def _requeue_context():
    return SimpleNamespace(host_policy=_HostPolicy.unrestricted())


def test_requeue_honors_the_threaded_known_set():
    """A threaded ``known`` (#548) is used as-is, not re-derived (#558).

    The dead re-derivation wiped the threaded set on every transient retry -- an O(visited) backslide the
    caller's discard-then-requeue sequencing accidentally masked.
    """
    job = _requeue_job(
        policy=read_policy(crawl_policy(limits={"max_pages": 5})), visited=["https://far.test/"]
    )
    known = {canonical("https://near.test/")}

    with patch(
        "crawlutron.admission.admission.admitted_page_identities",
        side_effect=AssertionError("threaded set re-derived"),
    ):
        outcome = requeue_admitted_pages(
            job,
            [
                FrontierEntry(url=canonical("https://near.test/"), depth=1),
                FrontierEntry(url=canonical("https://new.test/"), depth=1),
            ],
            _requeue_context(),
            known=known,
        )

    assert [entry.url.raw for entry in job.frontier] == ["https://new.test/"]
    assert outcome.accepted == 1
    assert canonical("https://near.test/") in known


class TestRequeueOvercommitContract:
    """``cap_blocked`` and ``cap_overcommitted`` must mean opposite things.

    The requeue path once reported an admitted count as ``cap_blocked``, so a
    reader found one candidate both refused and present.
    """

    def test_requeue_past_the_cap_admits_and_reports_overcommit_not_blocked(self):
        job = _requeue_job(
            policy=read_policy(crawl_policy(limits={"max_pages": 2})),
            visited=["https://a.test/", "https://b.test/"],
        )

        outcome = requeue_admitted_pages(
            job,
            [FrontierEntry(url=canonical("https://c.test/"), depth=1)],
            _requeue_context(),
        )

        assert [entry.url.raw for entry in job.frontier] == ["https://c.test/"]
        assert outcome.accepted == 1
        assert outcome.cap_overcommitted == 1
        assert outcome.cap_blocked is False, "admitting past the cap is not a refusal"
        assert job.stats["cap_overcommitted"] == 1

    def test_requeue_under_the_cap_is_plain_admission_with_no_cap_signal(self):
        job = _requeue_job(
            policy=read_policy(crawl_policy(limits={"max_pages": 2})), visited=["https://a.test/"]
        )

        outcome = requeue_admitted_pages(
            job,
            [FrontierEntry(url=canonical("https://b.test/"), depth=1)],
            _requeue_context(),
        )

        assert outcome.accepted == 1
        assert outcome.cap_blocked is False
        assert outcome.cap_overcommitted == 0
        # Real job state carries the counters at zero; the contract is no
        # overcommit SIGNAL, i.e. the counter never leaves 0.
        assert job.stats["cap_overcommitted"] == 0
        assert job.stats["cap_truncated"] == 0

    async def test_normal_admission_refuses_past_the_cap_and_flags_no_overcommit(self):
        """The ordinary path refuses, and the two signals never both fire.

        With the two tests above this is the whole contract: refusal and overcommit
        are opposites, each on exactly one path, told apart by which number is non-zero.
        """
        frontier: list[NormalizedUrl] = []
        outcome = await admit(
            ["https://example.test/one", "https://example.test/two"],
            frontier=frontier,
            max_pages=1,
            robots_allows=lambda url: _allowed(),
            robots_crawl_delay=_no_crawl_delay,
            commit_crawl_delay=lambda domain, delay: None,
        )

        assert outcome.cap_blocked is True, "the cap refused the second link"
        assert outcome.cap_overcommitted == 0, "a refusal is not an overcommit"
        assert [url.raw for url in frontier] == ["https://example.test/one"]
