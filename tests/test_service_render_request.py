"""TestServiceRenderRequest coverage tests (split from tests/test_coverage_gaps.py)."""

import pytest

from crawlutron.models.browser_pool_exhausted import BrowserPoolExhaustedError
from tests._browser_doubles import _fake_browser
from tests._render_producer import render_stub_request


class TestServiceRenderRequest:
    # Uses the shared _fake_browser worker factory.

    async def test_render_request_success(self):
        out = await render_stub_request(
            {"url": "http://127.0.0.1:1/x", "options": {"include_html": True, "respect_robots": False}}
        )
        assert out["submitted_count"] == 1
        assert out["results"][0].status == "success"

    async def test_render_request_disallowed_url_is_not_accepted(self):
        with pytest.raises(ValueError, match="invalid_url"):
            await render_stub_request({"url": "not a url"})

    async def test_render_request_duplicate_urls_return_one_result_each(self):
        """Exact-duplicate URLs in one request collapse to a single submission."""
        out = await render_stub_request(
            {"urls": ["http://127.0.0.1:1/x", "http://127.0.0.1:1/x"], "options": {"respect_robots": False}}
        )
        assert out["submitted_count"] == 1
        assert len(out["results"]) == 1
        assert out["results"][0].status == "success"

    async def test_render_request_batch_exceeded(self):
        with pytest.raises(ValueError):
            # Distinct URLs: the cap counts unique URLs after dedup.
            await render_stub_request({"urls": [f"http://127.0.0.1:1/x{i}" for i in range(1000)]})

    async def test_render_worker_exception_does_not_leak_raw_error_text(self):
        """A worker failure must surface a stable code, not the exception text: the
        missing-slot result carried ``error=str(error)`` and pure serialization shipped
        raw text (DNS names, paths, secrets) out to /v1/render verbatim -- the exact leak.
        """
        secret = "SECRET_TOKEN_ABC123_INTERNAL_PATH=/etc"

        def worker(job):
            raise RuntimeError(f"boom: {secret}")

        out = await render_stub_request(
            {"url": "http://127.0.0.1:1/x", "options": {"respect_robots": False}}, worker=worker
        )
        error = out["results"][0].error
        assert error is not None
        assert secret not in error, f"raw exception text leaked into the response: {error!r}"
        # RuntimeError classifies to the stable network_error code.
        assert error == "network_error"


class TestRenderPoolExhaustionCensus:
    """The owner-ruled /v1/crawl contract for /v1/render: a capacity failure is a
    per-item result; the batch raises only when EVERY slot is exhausted (#984).
    """

    async def test_one_exhausted_slot_keeps_the_completed_results(self):
        success = _fake_browser(html="<html></html>", text="ok")
        exhausted = _fake_browser(status="failed", classification="browser_pool_exhausted")

        def worker(job):
            return exhausted(job) if job.index == 0 else success(job)

        out = await render_stub_request(
            {
                "urls": ["http://127.0.0.1:1/x", "http://127.0.0.1:1/y"],
                "options": {"respect_robots": False},
            },
            worker=worker,
        )

        assert out["submitted_count"] == 2
        assert out["results"][0].classification == "browser_pool_exhausted"
        assert out["results"][0].status == "failed"
        assert out["results"][1].status == "success"

    async def test_a_worker_raising_pool_exhaustion_is_a_per_item_failure(self):
        success = _fake_browser()

        def worker(job):
            if job.index == 0:
                raise BrowserPoolExhaustedError("pool exhausted in test")
            return success(job)

        out = await render_stub_request(
            {
                "urls": ["http://127.0.0.1:1/x", "http://127.0.0.1:1/y"],
                "options": {"respect_robots": False},
            },
            worker=worker,
        )

        assert out["results"][0].classification == "browser_pool_exhausted"
        assert out["results"][0].status == "failed"
        assert out["results"][1].status == "success"

    async def test_every_slot_exhausted_raises_the_pool_error(self):
        exhausted = _fake_browser(status="failed", classification="browser_pool_exhausted")

        with pytest.raises(BrowserPoolExhaustedError):
            await render_stub_request(
                {
                    "urls": ["http://127.0.0.1:1/x", "http://127.0.0.1:1/y"],
                    "options": {"respect_robots": False},
                },
                worker=exhausted,
            )

    async def test_mixed_exhaustion_and_failure_are_both_per_item(self):
        exhausted = _fake_browser(status="failed", classification="browser_pool_exhausted")

        def worker(job):
            if job.index == 0:
                return exhausted(job)
            raise RuntimeError("boom")

        out = await render_stub_request(
            {
                "urls": ["http://127.0.0.1:1/x", "http://127.0.0.1:1/y"],
                "options": {"respect_robots": False},
            },
            worker=worker,
        )

        assert [result.classification for result in out["results"]] == [
            "browser_pool_exhausted",
            "network_error",
        ]
        assert all(result.status == "failed" for result in out["results"])

    async def test_zero_slots_is_an_empty_envelope_not_an_exhausted_pool(self):
        """``all(())`` is vacuously true: the census must not read an empty batch as
        exhausted. The exactly-one-of validator refuses this payload, so construct
        around it to reach the census' empty boundary."""
        from crawlutron.config.settings import CrawlerSettings
        from crawlutron.models.render_request import RenderRequest
        from crawlutron.service.render import render_request

        payload = RenderRequest.model_construct(url=None, urls=[])
        out = await render_request(payload, settings=CrawlerSettings.from_mapping(), worker=_fake_browser())

        assert out["submitted_count"] == 0
        assert out["results"] == []

    async def test_a_dropped_slot_reports_one_verdict_and_its_failure_metadata(self):
        """A worker breaking its result contract is refused at the receive point;
        the slot still reports one verdict in both fields, with the retryable
        metadata every other terminal producer sets.
        """

        class _StatusOnlyProbe:
            status = "success"
            elapsed_ms = 0

        out = await render_stub_request(
            {"url": "http://127.0.0.1:1/x", "options": {"respect_robots": False}},
            worker=lambda job: _StatusOnlyProbe(),
        )

        assert out["submitted_count"] == 1
        assert len(out["results"]) == 1
        item = out["results"][0]
        assert item.status == "failed"
        assert item.classification == item.error == "unknown_error"
        assert item.metadata["retryable"] is True
        assert item.metadata["error_code"] == "unknown_error"
