"""A crawl whose only seed dies must report the failure, never an empty completion.

An empty result list reads as "crawled everything, found nothing". A launch
failure is a failure of the run, and the caller must be able to tell them apart.
"""

from crawlutron.models.browser_launch_failed import BrowserLaunchFailed
from crawlutron.vocabulary.strategies import BROWSER_HEADLESS
from crawlutron.vocabulary.taxonomy import is_transient_classification
from tests._browser_doubles import _fake_browser
from tests._crawl_runners import run_crawl_async
from tests._policy_factories import crawl_limits, crawl_policy


class LauncherFault(BrowserLaunchFailed):
    """The launch failure ``BrowserDriver`` raises: an ``Exception``, never a ``BaseException``."""


_POLICY = crawl_policy(
    [BROWSER_HEADLESS],
    limits=crawl_limits(respect_robots=False, max_depth=0),
)


async def test_the_only_seed_failing_to_launch_is_a_terminal_failure():
    """The one URL died before rendering; that is a failed run, not zero results."""

    async def dead_launcher(job):
        raise LauncherFault("browser launch failed: executable not found")

    envelope = await run_crawl_async(
        {"url": "http://a.example/page", "policy": _POLICY},
        browser_worker=dead_launcher,
    )

    results = envelope["results"]
    assert len(results) == 1, f"the dead seed reported {len(results)} results: {results}"
    assert results[0].status == "failed", results[0]
    assert results[0].classification == "value_error", results[0]
    assert results[0].diagnostics["retryable"] is False, results[0].diagnostics
    assert not is_transient_classification(results[0].classification), results[0]


async def test_a_rendered_page_with_no_links_still_completes():
    """The other arm: the seed launched, the page yielded nothing -- that completes."""
    empty_page = _fake_browser(html="<html><body>nothing here</body></html>", text="nothing here")

    envelope = await run_crawl_async(
        {"url": "http://a.example/page", "policy": _POLICY},
        browser_worker=empty_page,
    )

    results = envelope["results"]
    assert len(results) == 1, results
    assert results[0].status == "success", results[0]
    assert results[0].discovered_link_count == 0, results[0]
