"""#342/#2037: ``post_webhook`` must not materialise the payload 3x before the size check.

The old shape built ``dict(payload)`` + the full JSON str + the full bytes before
``len()``; the serialiser now bails as soon as the running byte count crosses the cap.
"""

from __future__ import annotations

import asyncio
import json
import tracemalloc
import unittest.mock as mock
from collections.abc import Iterator

import pytest

from crawlutron.models.webhook_target import WebhookTarget
from crawlutron.service import webhooks
from safe_url.host_policy import HostPolicy


def _payload(n_results: int) -> dict[str, object]:
    return {
        "request_id": "crawl_probe",
        "results": [
            {"url": f"http://example.com/{i}", "text": "x" * 200, "markdown": None} for i in range(n_results)
        ],
    }


def _record_chunks(monkeypatch: pytest.MonkeyPatch, payload: dict[str, object]) -> list[int]:
    """Patch the ``json`` door so the payload's own chunks are measured, nothing else."""
    sizes: list[int] = []

    class RecordingEncoder(json.JSONEncoder):
        def iterencode(self, o: object, _one_shot: bool = False) -> Iterator[str]:
            # Identity, not a name: any other object through this door is not counted.
            counted = o is payload
            for chunk in super().iterencode(o, _one_shot):
                if counted:
                    sizes.append(len(chunk))
                yield chunk

    monkeypatch.setattr(json, "JSONEncoder", RecordingEncoder)
    return sizes


def _post_webhook(payload: dict[str, object], *, trace: bool) -> tuple[int | None, int | None]:
    """One ``post_webhook`` with the transport mocked; ``(peak bytes, delivered bytes)``."""
    target = WebhookTarget.admit("https://webhook.example.com/cb", host_policy=HostPolicy.unrestricted())
    with mock.patch.object(webhooks, "deliver_pinned_webhook", mock.AsyncMock()) as deliver:
        if trace:
            tracemalloc.start()
        asyncio.run(webhooks.post_webhook(target, payload))
        peak: int | None = None
        if trace:
            _cur, peak = tracemalloc.get_traced_memory()
            tracemalloc.stop()
    args = deliver.await_args.args if deliver.await_args is not None else ()
    return peak, (len(args[1]) if deliver.await_count else None)


def _deliver(payload: dict[str, object]) -> int | None:
    """The byte length handed to the delivery door, or ``None`` when nothing was sent."""
    return _post_webhook(payload, trace=False)[1]


def _probe_peak(payload: dict[str, object]) -> tuple[int, int | None]:
    """Peak traced bytes over one ``post_webhook`` call, plus the delivered size."""
    peak, delivered = _post_webhook(payload, trace=True)
    assert peak is not None
    return peak, delivered


@pytest.mark.parametrize(
    ("n_results", "cap", "ratio"),
    [(6000, 10_485_760, 2.0), (200_000, 10_485_760, 2.0)],
    ids=["near-cap", "oversized"],
)
def test_payload_peak_stays_bounded(monkeypatch, n_results, cap, ratio):
    """Coarse guard (~1.03x measured); the chunk census below is the mechanism pin."""
    monkeypatch.setenv("CRAWLUTRON_MAX_WEBHOOK_SIZE", str(cap))
    payload = _payload(n_results)
    peak, delivered = _probe_peak(payload)
    if delivered is not None:
        assert delivered == len(json.dumps(payload))
    else:
        assert n_results != 6000, "the near-cap payload must still be delivered"
    assert peak < ratio * (delivered or cap), f"peak {peak} vs bound {ratio * (delivered or cap)}"


def test_a_near_cap_payload_is_serialized_one_chunk_at_a_time(monkeypatch):
    """Kills the historical mutant: ``json.dumps`` materialising str and bytes at once."""
    cap = 10_485_760
    monkeypatch.setenv("CRAWLUTRON_MAX_WEBHOOK_SIZE", str(cap))
    payload = _payload(6000)
    sizes = _record_chunks(monkeypatch, payload)
    delivered = _deliver(payload)
    assert delivered is not None, "the near-cap payload must be delivered"
    assert len(sizes) > 1, f"one chunk for the whole {delivered}-byte body"
    assert max(sizes) < delivered, "one chunk carried the entire payload"
    assert sum(sizes) == delivered, "the payload was serialised more than once"


def test_an_oversized_payload_stops_within_one_chunk_of_the_cap(monkeypatch):
    """Kills the mutant that builds the whole 53 MB str before comparing it to the cap."""
    cap = 10_485_760
    monkeypatch.setenv("CRAWLUTRON_MAX_WEBHOOK_SIZE", str(cap))
    payload = _payload(200_000)
    sizes = _record_chunks(monkeypatch, payload)
    assert _deliver(payload) is None, "an oversized payload must be refused"
    assert sum(sizes) > cap, "the serialiser never reached the cap"
    assert sum(sizes) <= cap + max(sizes), f"wrote {sum(sizes)} past a {cap} cap"


def test_the_payload_is_rendered_exactly_once(monkeypatch):
    """Kills the historical 3x mutant: one rendering of the caller's own object."""
    monkeypatch.setenv("CRAWLUTRON_MAX_WEBHOOK_SIZE", "10485760")
    payload = _payload(6000)
    rendered: list[object] = []
    real = webhooks.encode_json_bounded

    def counting(value: object, *, max_bytes: int) -> bytes | None:
        rendered.append(value)
        return real(value, max_bytes=max_bytes)

    monkeypatch.setattr(webhooks, "encode_json_bounded", counting)
    assert _deliver(payload) is not None
    assert len(rendered) == 1 and rendered[0] is payload, "the payload was copied or rendered again"
