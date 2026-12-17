"""Whole-site jobs accumulate policy decisions on their durable status row."""

from __future__ import annotations

from crawlutron.models.json_value import JsonValue
from crawlutron.models.policy_manifest import PolicyDecision, PolicyManifest, PolicyRule
from tests._job_drivers import job_limits
from tests._job_harnesses import ScriptedExecute, run_api_job
from tests._result_builders import engine_result


async def test_whole_site_job_manifest_carries_link_admission_decisions(client, job_store):
    root = "https://example.test/root"
    excluded = "https://example.test/excluded"
    included = "https://example.test/included"
    engine = ScriptedExecute(
        {
            root: [engine_result(root, "rendered", links=[excluded, included])],
            included: [engine_result(included, "rendered")],
        }
    )
    policy: dict[str, JsonValue] = {
        "limits": {"max_depth": 1, "max_pages": 10, "respect_robots": False},
        "scope": included,
    }
    job = await run_api_job(client, job_store, root, engine, policy)
    expected = PolicyDecision(url=excluded, verdict="denied", rule=PolicyRule.SCOPE)
    assert job.policy_manifest == PolicyManifest(
        decisions=[expected], decisions_truncated=False, decision_count=1
    )
    response = await client.get(f"/v1/jobs/{job.job_id}")
    assert response.status_code == 200
    assert response.json()["policy_manifest"] == job.policy_manifest.model_dump(mode="json")


async def test_whole_site_job_manifest_accumulates_batch_envelopes(client, job_store):
    root = "https://example.test/root"
    expected = PolicyManifest(
        decisions=[PolicyDecision(url=root, verdict="denied", rule=PolicyRule.ROBOTS_DISALLOW)],
        decisions_truncated=False,
        decision_count=1,
    )

    class _ManifestExecute(ScriptedExecute):
        async def __call__(self, payload_dict, *, settings, shutdown_event):
            envelope = await super().__call__(payload_dict, settings=settings, shutdown_event=shutdown_event)
            envelope["policy_manifest"] = expected
            return envelope

    engine = _ManifestExecute({root: [engine_result(root, "rendered")]})
    job = await run_api_job(client, job_store, root, engine, job_limits(max_depth=0, max_pages=1))
    assert job.policy_manifest == expected
    response = await client.get(f"/v1/jobs/{job.job_id}")
    assert response.status_code == 200
    assert response.json()["policy_manifest"] == expected.model_dump(mode="json")
