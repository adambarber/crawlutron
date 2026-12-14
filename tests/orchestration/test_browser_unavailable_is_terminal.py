"""A config with no renderer is terminal; the crash label stays transient.

The two conditions once shared ``browser_crash``, which the taxonomy calls worth
another pass -- so a static "no browser worker" config requeued forever.
"""

from __future__ import annotations

from crawlutron.transport.scheduler import DomainScheduler
from crawlutron.vocabulary.strategies import BROWSER_HEADLESS, HTTP_DECLARED_CRAWLER
from crawlutron.vocabulary.taxonomy import CrawlClassification, is_transient_classification
from tests._chain_policies import chain_policy
from tests._crawl_runners import run_chain
from tests._fetch_doubles import FetcherDouble


async def test_a_disabled_browser_config_never_requeues():
    """No renderer configured is our own condition: terminal, never re-eligible.

    Killer mutant: labelling this ``browser_crash`` -- the row reds because the
    taxonomy calls a crash worth another pass, so the frontier requeues forever.
    """
    result = await run_chain(
        "http://example.com/page",
        policy=chain_policy(BROWSER_HEADLESS),
        browser_worker=None,
    )

    assert result.error == "browser_worker_unavailable", result.error
    assert not is_transient_classification(result.classification), (
        f"a disabled-browser config requeues: {result.classification}"
    )


async def test_a_real_browser_crash_stays_transient():
    """The crash label stays transient in the roster the SDK contract publishes.

    Killer mutant: dropping the declared member from the transient roster while
    fixing the requeue -- a renderer that died loses its retry meaning too.
    """
    assert is_transient_classification(CrawlClassification.browser_crash.value)


async def test_a_browser_pin_without_a_worker_falls_back_to_the_http_rung():
    """A pin naming a renderer this config lacks must re-climb, not strand the page.

    Killer mutant: dropping the refusal arm from ``_invalidates_pin`` -- the walk
    advances past the truncated rung and ends on a terminal failure.
    """
    fetcher = FetcherDouble(lambda _url, _sent, *_: (200, b"<html>ok</html>", "text/html"))
    scheduler = DomainScheduler(global_limit=8, per_domain_limit=8, delay_seconds=0.0)
    scheduler.set_pinned_strategy("example.com", BROWSER_HEADLESS)

    result = await run_chain(
        fetcher=fetcher,
        scheduler=scheduler,
        policy=chain_policy(HTTP_DECLARED_CRAWLER, BROWSER_HEADLESS),
        browser_worker=None,
    )

    assert result.status == "success", result.classification
