"""A config with no renderer is terminal; a real renderer crash stays transient.

The two conditions shared one label (``browser_crash``), which the taxonomy calls
worth another pass -- so a static "no browser worker" config requeued forever.
"""

from __future__ import annotations

from crawlutron.vocabulary.strategies import BROWSER_HEADLESS
from crawlutron.vocabulary.taxonomy import is_transient_classification
from tests._crawl_runners import run_chain


async def test_a_disabled_browser_config_never_requeues():
    """No renderer configured is our own condition: terminal, never re-eligible.

    Killer mutant: labelling this ``browser_crash`` -- the row reds because the
    taxonomy calls a crash worth another pass, so the frontier requeues forever.
    """
    result = await run_chain(
        "http://example.com/page",
        policy={"strategies": [BROWSER_HEADLESS], "extraction": "full", "headers": {}},
        browser_worker=None,
    )

    assert result.error == "browser_worker_unavailable", result.error
    assert not is_transient_classification(result.classification), (
        f"a disabled-browser config requeues: {result.classification}"
    )


async def test_a_real_browser_crash_stays_transient():
    """A renderer that died mid-page is a different condition: worth another pass.

    Killer mutant: dropping browser_crash from TRANSIENT_CLASSIFICATIONS while fixing
    the config-gap requeue -- the two conditions must stay tellable apart.
    """
    assert is_transient_classification("browser_crash")
