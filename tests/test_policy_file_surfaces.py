"""Policy file surfaces: retained hash, discovery reflection, envelopes and precedence."""

from __future__ import annotations

import hashlib
import logging
from pathlib import Path

from crawlutron.admission.policy import PolicyTier, validate_wire_policy
from crawlutron.config.policy_file import load_policy_file
from crawlutron.config.settings import CrawlerSettings
from crawlutron.config.settings_cache import (
    SettingsStore,
    get_cached_policy_file,
    get_cached_settings,
    install_settings_store,
)
from crawlutron.models.crawl_policy import POLICY_SCHEMA_VERSION
from crawlutron.models.json_value import JsonValue
from crawlutron.models.result_record import ProducerEnvelope
from crawlutron.service.response_shaping import (
    EnvelopeOptions,
    arender_response_from_result,
    aunified_response_from_result,
    build_unified_crawl_response,
)
from crawlutron_rest.discovery.capabilities import capabilities_payload
from crawlutron_rest.discovery.well_known import discovery_payload
from crawlutron_sdk.models import CapabilitiesResponse, CrawlResponse
from tests._app_factory import service_app
from tests._assertions import completed_crawl, submit_async_crawl
from tests._fetcher_factories import make_crawl_payload
from tests._policy_file_cases import VALID_POLICY, use_policy, write_policy
from tests._render_producer import render_stub_request
from tests._result_builders import engine_result
from tests.api._asgi_base import _AsgiEndpointTests

SHA_A = "a" * 64
SCHEMA_ONLY = f'schema_version = "{POLICY_SCHEMA_VERSION}"\n'


def _sha_of_text(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def _production_store(monkeypatch, tmp_path) -> tuple[Path, str]:
    path = use_policy(monkeypatch, tmp_path)
    install_settings_store(SettingsStore())
    return path, _sha_of_text(VALID_POLICY)


def test_the_settings_store_retains_the_loaded_policy_file(monkeypatch, tmp_path) -> None:
    """The production store keeps the PolicyFile it loaded, including its sha256.
    Killer mutant: SettingsStore.get_policy_file returns None.
    """
    path, expected = _production_store(monkeypatch, tmp_path)
    loaded = get_cached_policy_file()
    assert loaded is not None
    assert loaded.path == Path(path)
    assert loaded.sha256 == expected
    assert loaded.schema_version == POLICY_SCHEMA_VERSION
    assert get_cached_settings().default_timeout_seconds == 12


def test_get_policy_file_loads_the_store_on_first_read(monkeypatch, tmp_path) -> None:
    """Reading the policy file first triggers the one cached load, not a second parse.
    Killer mutant: get_policy_file returns before loading the store.
    """
    path, expected = _production_store(monkeypatch, tmp_path)
    loaded = get_cached_policy_file()
    assert loaded is not None and loaded.sha256 == expected
    assert get_cached_policy_file() is loaded


def test_no_policy_file_retains_none_and_logs_nothing(monkeypatch, caplog) -> None:
    """QUIET: no configured file means no loaded policy and no policy_file_loaded line.
    Killer mutant: log policy_file_loaded unconditionally, or return a stale file.
    """
    monkeypatch.delenv("CRAWLUTRON_POLICY_FILE", raising=False)
    install_settings_store(SettingsStore())
    with caplog.at_level(logging.INFO):
        assert get_cached_policy_file() is None
        assert get_cached_settings().default_timeout_seconds == 30
    assert not [record for record in caplog.records if record.getMessage() == "policy_file_loaded"]


def test_a_loaded_policy_file_logs_its_path_schema_and_sha(monkeypatch, tmp_path, caplog) -> None:
    """The startup load records one named line carrying the recorded file sha256.
    Killer mutant: drop the policy_file_loaded log, or log the wrong digest.
    """
    path, expected = _production_store(monkeypatch, tmp_path)
    install_settings_store(SettingsStore())
    with caplog.at_level(logging.INFO):
        get_cached_settings()
    lines = [record for record in caplog.records if record.getMessage() == "policy_file_loaded"]
    assert len(lines) == 1
    extra = lines[0].__dict__
    assert extra["policy_file_sha256"] == expected
    assert extra["policy_schema_version"] == POLICY_SCHEMA_VERSION
    assert str(path) in str(extra["policy_file"])


def test_discovery_payloads_accept_the_loaded_policy_file(tmp_path) -> None:
    """Both payload builders stamp the loaded file's sha256 into their typed record.
    Killer mutant: either payload hard-codes policy_file_sha256 to None.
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
    assert empty_discovery["policy_file_sha256"] is None
    assert empty_capabilities["policy_file_sha256"] is None


def test_the_sdk_mirrors_parse_the_policy_file_sha() -> None:
    """SDK response mirrors read the additive field and keep legacy bodies valid.
    Killer mutant: omit policy_file_sha256 from CrawlResponse or CapabilitiesResponse.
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
    legacy = CrawlResponse.model_validate(
        {
            "request_id": "r1",
            "submitted_count": 0,
            "policy_schema_version": POLICY_SCHEMA_VERSION,
            "success": True,
        }
    )
    assert legacy.policy_file_sha256 is None
    caps = CapabilitiesResponse.model_validate(
        {
            "service": "crawlutron",
            "version": "1.0.0",
            "policy_schema_version": POLICY_SCHEMA_VERSION,
            "policy_file_sha256": SHA_A,
        }
    )
    assert caps.policy_file_sha256 == SHA_A


async def test_the_crawl_envelope_adapter_carries_the_policy_sha() -> None:
    """The one adapter passes a producer's stamped policy hash onto the wire model.
    Killer mutant: _envelope_options drops the policy_file_sha256 read.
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
    legacy: ProducerEnvelope = {
        "request_id": "req-legacy",
        "submitted_count": 0,
        "policy_schema_version": POLICY_SCHEMA_VERSION,
        "results": [],
    }
    assert (await aunified_response_from_result(legacy)).policy_file_sha256 is None


async def test_envelope_options_carry_the_policy_sha_through_the_builder() -> None:
    """A direct EnvelopeOptions builder row passes its policy hash to the model.
    Killer mutant: _response_envelope stops passing policy_file_sha256.
    """
    response = build_unified_crawl_response(
        [],
        options=EnvelopeOptions(request_id="r1", policy_schema_version="v", policy_file_sha256=SHA_A),
    )
    assert response.policy_file_sha256 == SHA_A
    default = build_unified_crawl_response([])
    assert default.policy_file_sha256 is None


async def test_the_failure_webhook_envelope_carries_the_policy_sha(monkeypatch, tmp_path) -> None:
    """The async failure envelope also stamps the loaded policy file's sha256.
    Killer mutant: deliver_failure_webhook omits the EnvelopeOptions policy hash.
    """
    from crawlutron.service.async_crawl_publication import deliver_failure_webhook
    from crawlutron.service.effects import EffectContainer
    from tests._api_harnesses import admitted_webhook

    use_policy(monkeypatch, tmp_path, SCHEMA_ONLY)
    expected = _sha_of_text(SCHEMA_ONLY)
    captured: dict[str, object] = {}

    async def capture(_target: object, payload: dict[str, object]) -> None:
        captured["payload"] = payload

    monkeypatch.setattr("crawlutron.service.webhooks.post_webhook_guarded", capture)
    target = admitted_webhook("https://webhook.example.com/cb")
    await deliver_failure_webhook(target, "req-1", EffectContainer())
    payload = captured["payload"]
    assert isinstance(payload, dict)
    assert payload["policy_file_sha256"] == expected


async def test_the_render_producer_stamps_the_loaded_policy_sha(monkeypatch, tmp_path) -> None:
    """The render envelope carries the loaded policy hash and adapter preserves it.
    Killer mutant: _render_envelope omits policy_file_sha256.
    """
    use_policy(monkeypatch, tmp_path, SCHEMA_ONLY)
    expected = _sha_of_text(SCHEMA_ONLY)
    envelope = await render_stub_request({"url": "http://127.0.0.1:1/x"})
    assert envelope["policy_file_sha256"] == expected
    response = await arender_response_from_result(envelope)
    assert response.policy_file_sha256 == expected


class TestPolicyHashDiscovery(_AsgiEndpointTests):
    async def _hashes(self) -> tuple[object, object]:
        well_known = (await self.client.get("/.well-known/crawler-service")).json()
        capabilities = (await self.client.get("/v1/capabilities")).json()
        return well_known["policy_file_sha256"], capabilities["policy_file_sha256"]

    async def test_both_discovery_doors_advertise_the_loaded_policy_sha(self, monkeypatch, tmp_path) -> None:
        """The live discovery doors reflect the loaded policy file's recorded sha256.
        Killer mutant: either discovery router passes None instead of the cached file.
        """
        use_policy(monkeypatch, tmp_path, SCHEMA_ONLY)
        expected = _sha_of_text(SCHEMA_ONLY)
        assert await self._hashes() == (expected, expected)

    async def test_both_discovery_doors_report_null_without_a_policy_file(self, monkeypatch) -> None:
        """QUIET: no loaded file is reported as null, never a stale hash.
        Killer mutant: omit the policy_file_sha256 key when no file is loaded.
        """
        monkeypatch.delenv("CRAWLUTRON_POLICY_FILE", raising=False)
        assert await self._hashes() == (None, None)


class TestPolicyHashWire(_AsgiEndpointTests):
    def _payload(self) -> dict[str, JsonValue]:
        return make_crawl_payload(f"{self.base}/", policy={"strategies": ["HTTP_DECLARED_CRAWLER"]})

    async def test_v1_crawl_envelope_reports_the_loaded_policy_sha(self, monkeypatch, tmp_path) -> None:
        """The /v1/crawl envelope gains the loaded policy file's sha256.
        Killer mutant: request_pipeline omits the state policy_file_sha256 stamp.
        """
        use_policy(monkeypatch, tmp_path, SCHEMA_ONLY)
        expected = _sha_of_text(SCHEMA_ONLY)
        body = await completed_crawl(self.client, self._payload())
        assert body["policy_file_sha256"] == expected

    async def test_v1_crawl_envelope_reports_null_without_a_policy_file(self, monkeypatch) -> None:
        """QUIET: without a policy file the envelope carries null, keeping env-only bytes additive.
        Killer mutant: stamp a constant hash when get_cached_policy_file_sha256 returns None.
        """
        monkeypatch.delenv("CRAWLUTRON_POLICY_FILE", raising=False)
        body = await completed_crawl(self.client, self._payload())
        assert body["policy_file_sha256"] is None

    async def test_async_crawl_envelope_reports_the_loaded_policy_sha(self, monkeypatch, tmp_path) -> None:
        """The async runner builds its envelope from the producer's stamped policy hash.
        Killer mutant: async_crawl_runner drops the result policy_file_sha256 option.
        """
        use_policy(monkeypatch, tmp_path, SCHEMA_ONLY)
        expected = _sha_of_text(SCHEMA_ONLY)
        _request_id, completed = await submit_async_crawl(
            self.client,
            {
                "url": f"{self.base}/",
                "async_mode": True,
                "policy": {"strategies": ["HTTP_DECLARED_CRAWLER"]},
            },
            timeout=30.0,
            interval=0.1,
        )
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
    """The suite's ASGI app fixture exists; the wire rows above run against its transport.
    Killer mutant: remove the lazy module app factory.
    """
    assert service_app() is not None
