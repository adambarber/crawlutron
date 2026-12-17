"""The per-check tri-state: pass, refused:<reason>, or not_run, beside byte-stable checks.

A check that ran and passed is distinguishable from one that never ran after an
earlier refusal; the legacy ``checks`` table keeps its None-is-pass shape unchanged.
"""

from __future__ import annotations

import pytest
from pydantic import ValidationError

from crawlutron.config.settings import CrawlerSettings
from crawlutron.models.admit_response import AdmitResponse
from tests._app_harnesses import admit_app


async def _admit(settings: CrawlerSettings, payload: dict[str, object]) -> dict[str, object]:
    from tests._async_harnesses import serve

    async with serve(admit_app(settings)) as client:
        response = await client.post("/v1/admit", json=payload)
    return response.json()


async def test_admitted_url_marks_robots_not_run():
    body = await _admit(CrawlerSettings.from_mapping({}), {"url": "https://example.com/"})
    assert body["check_states"] == {
        "url": "pass",
        "host_policy": "pass",
        "egress": "pass",
        "robots": "not_run",
    }


async def test_invalid_url_refuses_url_and_marks_the_rest_not_run():
    from tests._app_factory import serve_fresh_app

    async with serve_fresh_app() as (_, client):
        response = await client.post("/v1/admit", json={"url": "https:///no-host", "check_robots": True})
    body = response.json()
    assert body["classification"] == "invalid_url"
    assert body["check_states"] == {
        "url": "refused:invalid_url",
        "host_policy": "not_run",
        "egress": "not_run",
        "robots": "not_run",
    }


async def test_host_denied_marks_url_and_egress_pass_and_robots_not_run():
    settings = CrawlerSettings.from_mapping({"CRAWLUTRON_DENIED_HOSTS": "blocked.test"})
    body = await _admit(settings, {"url": "https://blocked.test/secret"})
    assert body["classification"] == "host_denied"
    assert body["checks"] == {"url": None, "host_policy": "host_denied", "egress": None, "robots": None}
    assert body["check_states"] == {
        "url": "pass",
        "host_policy": "refused:host_denied",
        "egress": "not_run",
        "robots": "not_run",
    }


async def test_private_target_refuses_egress_after_url_and_host_policy_pass(monkeypatch):
    monkeypatch.delenv("CRAWLUTRON_ALLOW_PRIVATE_TARGETS", raising=False)
    from safe_url.host_policy import reset_private_target_memo

    reset_private_target_memo()
    body = await _admit(CrawlerSettings.from_mapping({}), {"url": "http://127.0.0.1:9/x"})
    assert body["classification"] == "private_network_target"
    assert body["check_states"] == {
        "url": "pass",
        "host_policy": "pass",
        "egress": "refused:private_network_target",
        "robots": "not_run",
    }


def test_check_states_vocabulary_is_closed():
    response = AdmitResponse(
        admitted=True,
        checks={"url": None, "host_policy": None, "egress": None, "robots": None},
        check_states={"url": "pass", "host_policy": "pass", "egress": "pass", "robots": "not_run"},
    )
    assert response.check_states["robots"] == "not_run"
    with pytest.raises(ValidationError):
        AdmitResponse(admitted=True, checks={}, check_states={"url": "maybe"})
