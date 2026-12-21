"""Policy file surfaces: coherent snapshot, discovery reflection, envelopes and precedence."""

from __future__ import annotations

import asyncio
import contextlib
import hashlib
from collections.abc import AsyncGenerator
from pathlib import Path

from httpx import AsyncClient

from crawlutron.admission.policy import PolicyTier, validate_wire_policy
from crawlutron.config.policy_file import load_policy_file
from crawlutron.config.settings import CrawlerSettings
from crawlutron.config.settings_cache import (
    SettingsStore,
    emit_configuration_logs,
    get_cached_configuration,
    get_cached_settings,
    install_settings_store,
)
from crawlutron.models.crawl_policy import POLICY_SCHEMA_VERSION
from crawlutron.models.json_value import JsonValue
from crawlutron.models.result_record import ProducerEnvelope
from crawlutron.service import job_lifecycle
from crawlutron.service.response_shaping import (
    EnvelopeOptions,
    arender_response_from_result,
    aunified_response_from_result,
    build_unified_crawl_response,
)
from crawlutron_rest.discovery.capabilities import capabilities_payload
from crawlutron_rest.discovery.well_known import discovery_payload
from crawlutron_sdk.models import CapabilitiesResponse, CrawlResponse
from tests._app_factory import serve_fresh_app, service_app
from tests._assertions import completed_crawl
from tests._fetcher_factories import make_crawl_payload
from tests._log_sink import last_record, records, service_json_sink
from tests._policy_file_cases import VALID_POLICY, settings_for, use_policy, write_policy
from tests._render_producer import render_stub_request
from tests._result_builders import engine_result

SHA_A = "a" * 64
SCHEMA_ONLY = f'schema_version = "{POLICY_SCHEMA_VERSION}"\n'


def _sha_of_text(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


@contextlib.asynccontextmanager
async def _with_policy(tmp_path: Path, policy) -> AsyncGenerator[AsyncClient, None]:
    async with serve_fresh_app(settings_for(tmp_path), policy_file=policy) as (app, client):
        app.state.shutdown_event = asyncio.Event()
        yield client


@contextlib.asynccontextmanager
async def _with_schema_policy(tmp_path: Path) -> AsyncGenerator[tuple[AsyncClient, str], None]:
    policy = load_policy_file(write_policy(tmp_path, SCHEMA_ONLY))
    async with _with_policy(tmp_path, policy) as client:
        yield client, _sha_of_text(SCHEMA_ONLY)


def _production_store(monkeypatch, tmp_path) -> tuple[Path, str]:
    path = use_policy(monkeypatch, tmp_path)
    install_settings_store(SettingsStore())
    return path, _sha_of_text(VALID_POLICY)


def test_the_settings_store_retains_the_loaded_policy_file(monkeypatch, tmp_path) -> None:
    """The production store keeps one coherent snapshot with the loaded policy file.
    Killer mutant: configuration drops the policy file mutant M21-cfg.
    """
    path, expected = _production_store(monkeypatch, tmp_path)
    snapshot = get_cached_configuration()
    loaded = snapshot.policy_file
    assert loaded is not None
    assert loaded.path == Path(path)
    assert loaded.sha256 == expected
    assert loaded.schema_version == POLICY_SCHEMA_VERSION
    assert get_cached_configuration() is snapshot
    assert get_cached_settings() is snapshot.settings
    assert snapshot.settings.default_timeout_seconds == 12


def test_configuration_loads_the_store_once_on_first_read(monkeypatch, tmp_path) -> None:
    """Reading the snapshot first triggers the one cached load, not a second parse.
    Killer mutant: configuration returns a fresh snapshot each call mutant M21-cfg.
    """
    _path, expected = _production_store(monkeypatch, tmp_path)
    snapshot = get_cached_configuration()
    assert snapshot.policy_file is not None and snapshot.policy_file.sha256 == expected
    assert get_cached_configuration() is snapshot


def test_no_policy_file_retains_none_and_logs_nothing(monkeypatch, tmp_path) -> None:
    """QUIET: no configured file means no loaded policy and no startup record.
    Killer mutant: emit a record with no policy loaded mutant M21d.
    """
    monkeypatch.delenv("CRAWLUTRON_POLICY_FILE", raising=False)
    install_settings_store(SettingsStore())
    log_file = tmp_path / "quiet.jsonl"
    with service_json_sink(log_file):
        snapshot = SettingsStore().configuration()
        emit_configuration_logs(snapshot)
        assert records(log_file) == []
    assert snapshot.policy_file is None
    assert snapshot.settings.default_timeout_seconds == 30


def test_a_loaded_policy_file_logs_its_path_schema_and_sha(monkeypatch, tmp_path) -> None:
    """The startup load emits one named JSON record carrying the recorded file sha256.
    Killer mutant: drop the loaded record's sha extra mutant M21-extra.
    """
    path, expected = _production_store(monkeypatch, tmp_path)
    log_file = tmp_path / "loaded.jsonl"
    with service_json_sink(log_file):
        snapshot = SettingsStore().configuration()
        assert records(log_file) == []
        emit_configuration_logs(snapshot)
    record = last_record(log_file)
    assert record["message"] == "policy_file_loaded"
    assert record["level"] == "INFO"
    assert record["service"] == "crawlutron"
    assert record["policy_file_sha256"] == expected
    assert record["policy_schema_version"] == POLICY_SCHEMA_VERSION
    assert record["policy_file"] == str(path)


def test_discovery_payloads_carry_the_loaded_policy_file_or_omit_it(tmp_path) -> None:
    """Both payload builders stamp the loaded file's sha256 and omit the key when unset.
    Killer mutant: emit policy_file_sha256 None when unset mutant M13.
    """
    path = write_policy(tmp_path)
    policy = load_policy_file(path)
    settings = CrawlerSettings.from_mapping({})
    discovery = discovery_payload(settings, policy_file=policy)
    capabilities = capabilities_payload(settings, policy_file=policy)
    assert discovery["policy_file_sha256"] == policy.sha256
    assert capabilities["policy_file_sha256"] == policy.sha256
    empty_discovery = discovery_payload(settings)
    empty_capabilities = capabilities_payload(settings)
    assert "policy_file_sha256" not in empty_discovery
    assert "policy_file_sha256" not in empty_capabilities


def test_the_sdk_mirrors_parse_and_omit_the_policy_file_sha() -> None:
    """SDK response mirrors read the additive field, keep legacy bodies valid, omit nulls.
    Killer mutant: remove exclude_if so null fields serialize mutant M12.
    """
    assert "policy_file_sha256" in CrawlResponse.model_fields
    assert "policy_file_sha256" in CapabilitiesResponse.model_fields
    crawled = CrawlResponse.model_validate(
        {
            "request_id": "r1",
            "submitted_count": 0,
            "policy_schema_version": POLICY_SCHEMA_VERSION,
            "success": True,
            "policy_file_sha256": SHA_A,
        }
    )
    assert crawled.policy_file_sha256 == SHA_A
    assert crawled.model_dump()["policy_file_sha256"] == SHA_A
    legacy = CrawlResponse.model_validate(
        {
            "request_id": "r1",
            "submitted_count": 0,
            "policy_schema_version": POLICY_SCHEMA_VERSION,
            "success": True,
        }
    )
    assert legacy.policy_file_sha256 is None
    assert "policy_file_sha256" not in legacy.model_dump()
    caps = CapabilitiesResponse.model_validate(
        {
            "service": "crawlutron",
            "version": "1.0.0",
            "policy_schema_version": POLICY_SCHEMA_VERSION,
            "policy_file_sha256": SHA_A,
        }
    )
    assert caps.policy_file_sha256 == SHA_A
    quiet_caps = CapabilitiesResponse.model_validate(
        {"service": "crawlutron", "version": "1.0.0", "policy_schema_version": POLICY_SCHEMA_VERSION}
    )
    assert "policy_file_sha256" not in quiet_caps.model_dump()


async def test_the_crawl_envelope_adapter_carries_the_policy_sha() -> None:
    """The one adapter passes a producer's stamped policy hash onto the wire model.
    Killer mutant: remove exclude_if so quiet models serialize null mutant M12.
    """
    envelope: ProducerEnvelope = {
        "request_id": "req-sha",
        "submitted_count": 1,
        "policy_schema_version": POLICY_SCHEMA_VERSION,
        "policy_file_sha256": SHA_A,
        "results": [engine_result("http://example.com/a", "rendered")],
    }
    response = await aunified_response_from_result(envelope)
    assert response.policy_file_sha256 == SHA_A
    assert response.model_dump()["policy_file_sha256"] == SHA_A
    legacy: ProducerEnvelope = {
        "request_id": "req-legacy",
        "submitted_count": 0,
        "policy_schema_version": POLICY_SCHEMA_VERSION,
        "results": [],
    }
    quiet = await aunified_response_from_result(legacy)
    assert quiet.policy_file_sha256 is None
    assert "policy_file_sha256" not in quiet.model_dump()


async def test_envelope_options_carry_the_policy_sha_through_the_builder() -> None:
    """A direct EnvelopeOptions builder row passes its policy hash to the model.
    Killer mutant: remove exclude_if so quiet models serialize null mutant M12.
    """
    response = build_unified_crawl_response(
        [],
        options=EnvelopeOptions(request_id="r1", policy_schema_version="v", policy_file_sha256=SHA_A),
    )
    assert response.policy_file_sha256 == SHA_A
    default = build_unified_crawl_response([])
    assert default.policy_file_sha256 is None
    assert "policy_file_sha256" not in default.model_dump()


async def test_the_failure_webhook_envelope_carries_or_omits_the_policy_sha(monkeypatch) -> None:
    """The async failure envelope stamps the explicit policy sha and omits it when unset.
    Killer mutant: remove exclude_if so quiet failure models serialize null mutant M12.
    """
    from crawlutron.service.async_crawl_publication import deliver_failure_webhook
    from crawlutron.service.effects import EffectContainer
    from tests._api_harnesses import admitted_webhook

    async def _payload(sha: str | None) -> dict[str, object]:
        captured: dict[str, object] = {}

        async def capture(_target: object, payload: dict[str, object]) -> None:
            captured["payload"] = payload

        monkeypatch.setattr("crawlutron.service.webhooks.post_webhook_guarded", capture)
        target = admitted_webhook("https://webhook.example.com/cb")
        await deliver_failure_webhook(target, "req-1", EffectContainer(), sha)
        payload = captured["payload"]
        assert isinstance(payload, dict)
        return payload

    loaded = await _payload(SHA_A)
    assert loaded["policy_file_sha256"] == SHA_A
    quiet = await _payload(None)
    assert "policy_file_sha256" not in quiet


async def test_the_render_producer_stamps_the_explicit_policy_sha(monkeypatch, tmp_path) -> None:
    """The render envelope carries the snapshot hash and adapter preserves it.
    Killer mutant: _render_envelope ignores policy_file_sha256 or reads a global.
    """
    expected = _sha_of_text(SCHEMA_ONLY)
    envelope = await render_stub_request({"url": "http://127.0.0.1:1/x"}, policy_file_sha256=expected)
    assert envelope["policy_file_sha256"] == expected
    response = await arender_response_from_result(envelope)
    assert response.policy_file_sha256 == expected
    quiet = await render_stub_request({"url": "http://127.0.0.1:1/x"})
    assert "policy_file_sha256" not in quiet
    assert "policy_file_sha256" not in (await arender_response_from_result(quiet)).model_dump()


async def _discovery_hashes(client) -> tuple[dict[str, JsonValue], dict[str, JsonValue]]:
    well_known = (await client.get("/.well-known/crawler-service")).json()
    capabilities = (await client.get("/v1/capabilities")).json()
    assert isinstance(well_known, dict) and isinstance(capabilities, dict)
    return well_known, capabilities


class TestPolicyHashDiscovery:
    async def test_both_discovery_doors_advertise_the_loaded_policy_sha(self, tmp_path) -> None:
        """The live discovery doors reflect the app snapshot's loaded policy sha.
        Killer mutant: discovery reads the global configuration store mutant M10.
        """
        path = write_policy(tmp_path, SCHEMA_ONLY)
        policy = load_policy_file(path)
        expected = _sha_of_text(SCHEMA_ONLY)
        async with _with_policy(tmp_path, policy) as client:
            well_known, capabilities = await _discovery_hashes(client)
            assert well_known["policy_file_sha256"] == expected
            assert capabilities["policy_file_sha256"] == expected

    async def test_both_discovery_doors_omit_the_key_without_a_policy_file(
        self, monkeypatch, tmp_path
    ) -> None:
        """QUIET: no loaded file omits the key entirely, never a stale or null field.
        Killer mutant: remove exclude_if so null discovery fields serialize mutant M12.
        """
        monkeypatch.setenv("CRAWLUTRON_POLICY_FILE", str(tmp_path / "hostile.toml"))
        async with serve_fresh_app(settings_for(tmp_path)) as (_app, client):
            well_known, capabilities = await _discovery_hashes(client)
            assert "policy_file_sha256" not in well_known
            assert "policy_file_sha256" not in capabilities
            content = (await client.get("/.well-known/crawler-service")).content
            assert b'"policy_file_sha256"' not in content


class TestPolicyHashWire:
    def _payload(self, base: str) -> dict[str, JsonValue]:
        return make_crawl_payload(f"{base}/", policy={"strategies": ["HTTP_DECLARED_CRAWLER"]})

    async def test_v1_crawl_envelope_reports_the_loaded_policy_sha(self, base_url, tmp_path) -> None:
        """The /v1/crawl envelope carries the app snapshot's policy sha256.
        Killer mutant: request pipeline drops the loaded-policy stamp mutant M21a.
        """
        async with _with_schema_policy(tmp_path) as (client, expected):
            body = await completed_crawl(client, self._payload(base_url))
            assert body["policy_file_sha256"] == expected

    async def test_v1_crawl_envelope_omits_the_key_without_a_policy_file(
        self, monkeypatch, base_url, tmp_path
    ) -> None:
        """QUIET: without a policy file the envelope omits the key, keeping env-only bytes.
        Killer mutant: remove exclude_if so quiet envelopes serialize null mutant M12.
        """
        monkeypatch.delenv("CRAWLUTRON_POLICY_FILE", raising=False)
        async with serve_fresh_app(settings_for(tmp_path)) as (app, client):
            app.state.shutdown_event = asyncio.Event()
            body = await completed_crawl(client, self._payload(base_url))
            assert "policy_file_sha256" not in body

    async def test_async_crawl_envelope_reports_the_loaded_policy_sha(self, tmp_path) -> None:
        """The async runner threads the snapshot hash through the producer's envelope.
        Killer mutant: pipeline omits the loaded-policy stamp mutant M21a.
        """
        async with _with_schema_policy(tmp_path) as (client, expected):
            response = await client.post(
                "/v1/crawl",
                json={
                    "url": "http://127.0.0.1:1/",
                    "async_mode": True,
                    "policy": {"strategies": ["HTTP_DECLARED_CRAWLER"]},
                },
            )
            assert response.status_code == 202, response.text
            request_id = response.json()["request_id"]
            task = job_lifecycle.tracked_task(request_id)
            assert task is not None
            await asyncio.gather(task)
            completed = await client.get(f"/v1/crawl/{request_id}")
            assert completed.status_code == 200, completed.text
            assert completed.json()["policy_file_sha256"] == expected


def test_policy_precedence_spans_wire_file_env_and_defaults(monkeypatch, tmp_path) -> None:
    """One row pins wire > policy file > environment > omitted default for each level.
    Killer mutant: swap the merge order so env overwrites the file tier.
    """
    use_policy(monkeypatch, tmp_path)
    monkeypatch.setenv("CRAWLUTRON_DEFAULT_TIMEOUT_SECONDS", "99")
    monkeypatch.setenv("CRAWLUTRON_PER_DOMAIN_DELAY_MS", "750")
    monkeypatch.delenv("CRAWLUTRON_MAX_BATCH_SIZE", raising=False)
    settings = SettingsStore().get()
    assert settings.per_domain_delay_ms == 750
    assert settings.max_batch_size == 50
    tier = PolicyTier.from_settings(settings)
    assert tier.timeout_seconds == 12
    assert tier.max_retries == 2
    stated = validate_wire_policy({"limits": {"timeout_seconds": 7}}, tier)
    assert stated.limits.timeout_seconds == 7
    assert stated.limits.max_retries == 2


def test_the_service_app_is_reachable_for_wire_rows() -> None:
    """The suite's ASGI app fixture exists; fresh-app rows above run against a fresh app.
    Killer mutant: remove the lazy module app factory.
    """
    assert service_app() is not None
