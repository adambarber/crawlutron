"""Whole-site jobs accumulate policy decisions on their durable status row."""

from __future__ import annotations

from crawlutron.models.json_value import JsonValue
from crawlutron.models.policy_manifest import PolicyDecision, PolicyManifest, PolicyRule
from crawlutron.service import job_runner
from crawlutron.storage.safe_db import allow_on_loop
from tests._job_drivers import job_limits
from tests._job_harnesses import ScriptedExecute, run_api_job, run_seeded_scripted_job
from tests._result_builders import engine_result


def _manifest_of(*decisions: PolicyDecision) -> PolicyManifest:
    return PolicyManifest(decisions=list(decisions), decisions_truncated=False, decision_count=len(decisions))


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


async def test_whole_site_job_manifest_accumulates_across_batches(client, job_store):
    root = "https://example.test/root"
    scope = "https://example.test/included"
    first_refused = "https://example.test/excluded-first"
    second_refused = "https://example.test/excluded-second"
    engine = ScriptedExecute(
        {
            root: [engine_result(root, "rendered", links=[first_refused, scope])],
            scope: [engine_result(scope, "rendered", links=[second_refused])],
        }
    )
    policy: dict[str, JsonValue] = {
        "limits": {"max_depth": 2, "max_pages": 10, "respect_robots": False},
        "scope": scope,
    }
    job = await run_api_job(client, job_store, root, engine, policy)
    expected = _manifest_of(
        PolicyDecision(url=first_refused, verdict="denied", rule=PolicyRule.SCOPE),
        PolicyDecision(url=second_refused, verdict="denied", rule=PolicyRule.SCOPE),
    )
    assert job.policy_manifest == expected
    assert set(engine.attempts) == {root, scope}


async def test_whole_site_job_sitemap_seed_preserves_prior_manifest_and_records_decisions(
    job_store, monkeypatch
):
    root = "https://example.test/root"
    scope = "https://example.test/included"
    excluded_seed = "https://example.test/excluded-seed"
    prior = PolicyDecision(url="https://example.test/prior", verdict="denied", rule=PolicyRule.SCOPE)
    prior_manifest = PolicyManifest(decisions=[prior], decisions_truncated=False, decision_count=1)

    async def _sitemap_candidates(root_url, _context, _container):
        assert root_url == root
        return [excluded_seed]

    monkeypatch.setattr(job_runner, "fetch_job_sitemap_candidates", _sitemap_candidates)

    def _seed_manifest(job, store):
        job.policy_manifest = prior_manifest
        with allow_on_loop():
            assert store.save(job)

    policy: dict[str, JsonValue] = {
        "limits": {"max_depth": 1, "max_pages": 10, "respect_robots": False},
        "discovery": {"robots": False, "sitemaps": True, "feeds": False},
        "scope": scope,
    }
    engine = ScriptedExecute({root: [engine_result(root, "rendered")]})
    job = await run_seeded_scripted_job(job_store, root, policy, engine, on_seeded=_seed_manifest)
    expected = _manifest_of(
        prior,
        PolicyDecision(url=excluded_seed, verdict="denied", rule=PolicyRule.SCOPE),
    )
    assert job.policy_manifest == expected


async def test_job_list_omits_manifest_while_detail_keeps_it(keyed_client, job_store):
    manifest = PolicyManifest(
        decisions=[
            PolicyDecision(
                url="https://example.test/private",
                verdict="denied",
                rule=PolicyRule.ROBOTS_DISALLOW,
                classification="robots_disallowed",
            )
        ],
        decisions_truncated=False,
        decision_count=1,
    )
    job = job_store.create("https://example.test/root", job_limits(max_depth=0, max_pages=1), owner="key_a")
    job.policy_manifest = manifest
    assert job_store.save(job)

    listed = await keyed_client.get("/v1/jobs")
    assert listed.status_code == 200
    row = next(item for item in listed.json()["jobs"] if item["job_id"] == job.job_id)
    assert row["policy_manifest"] is None

    detail = await keyed_client.get(f"/v1/jobs/{job.job_id}")
    assert detail.status_code == 200
    assert detail.json()["policy_manifest"] == manifest.model_dump(mode="json")
