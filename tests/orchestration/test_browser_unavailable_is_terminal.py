"""A config with no renderer is terminal, and a pin it cannot honour is dropped.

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


def _raising_worker(error: Exception):
    """A renderer double that dies the way the real one does: by raising.

    The chain classifies the exception, so the message is part of the input.
    """

    def worker(_job):
        raise error

    return worker


async def test_a_disabled_browser_config_never_requeues():
    """No renderer configured is our own condition: terminal, never re-eligible.

    Killer mutant: labelling this ``browser_crash`` -- the taxonomy calls a crash worth
    another pass, so the frontier requeues forever. The fetcher is an explicit double.
    """
    fetcher = FetcherDouble(lambda _url, _sent, *_: (200, b"<html>ok</html>", "text/html"))

    result = await run_chain(
        "http://example.com/page",
        fetcher=fetcher,
        policy=chain_policy(BROWSER_HEADLESS),
        browser_worker=None,
    )

    assert result.error == "browser_worker_unavailable", result.error
    assert not is_transient_classification(result.classification), (
        f"a disabled-browser config requeues: {result.classification}"
    )


async def test_a_real_browser_crash_stays_transient():
    """If a renderer dies, its verdict is retried -- the roster says so, and the
    producer in ``transport/browser.py`` is what gives this label a subject (the
    sibling AST row guards it). Killer mutant: dropping this member from the roster.
    """
    assert is_transient_classification(CrawlClassification.browser_crash.value)


async def test_a_browser_pin_without_a_worker_falls_back_to_the_http_rung():
    """A pin naming a renderer this config lacks must re-climb, not strand the page.

    Killer mutant: dropping the refusal arm from the pin gate -- the walk advances
    past the truncated rung and ends on a terminal failure with the pin still set.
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
    assert scheduler.get_pinned_strategy("example.com") != BROWSER_HEADLESS, (
        "the config refusal left the dead strategy pinned, so the next page re-walks it"
    )


async def test_a_pin_survives_a_failure_that_is_not_its_fault():
    """The quiet side: a pinned rung failing for a page reason keeps the pin.

    Killer mutant: widening the pin gate to clear on any failure -- the walk then
    re-descends and re-dials a host whose verdict was already a page failure.
    """
    scheduler = DomainScheduler(global_limit=8, per_domain_limit=8, delay_seconds=0.0)
    scheduler.set_pinned_strategy("example.com", BROWSER_HEADLESS)
    unclimbed = FetcherDouble(lambda _url, _sent, *_: (200, b"<html>http rung</html>", "text/html"))

    result = await run_chain(
        fetcher=unclimbed,
        scheduler=scheduler,
        policy=chain_policy(HTTP_DECLARED_CRAWLER, BROWSER_HEADLESS),
        browser_worker=_raising_worker(RuntimeError("boom")),
    )

    # The pinned rung failed for a page reason, so the walk ends there: a cleared pin
    # would instead re-descend and the lower rung's dial count is the oracle.
    assert result.classification == "network_error", result.classification
    assert unclimbed.calls == [], "a page failure dropped the pin and re-climbed below it"
