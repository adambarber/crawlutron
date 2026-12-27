"""Startup logging order, coherent snapshot threading, audit single-load and padding rows."""

from __future__ import annotations

import asyncio
import hashlib
import logging
from pathlib import Path

import pytest

from crawlutron.config.policy_file import PolicyFileRefusal, load_policy_file
from crawlutron.config.settings import CrawlerSettings
from crawlutron.config.settings_cache import (
    SettingsStore,
    emit_configuration_logs,
    get_cached_configuration,
    get_cached_settings,
    install_settings_store,
    load_configuration,
)
from crawlutron.models.crawl_policy import POLICY_SCHEMA_VERSION
from crawlutron.service.store_shutdown import close_app_stores
from tests._app_factory import checked_create_app, checked_create_app_from_env
from tests._async_harnesses import serve
from tests._log_sink import RecordingHandler, bare_root_logging, records, service_json_sink, sink_text
from tests._policy_file_cases import VALID_POLICY, settings_for, write_policy

SCHEMA_ONLY = f'schema_version = "{POLICY_SCHEMA_VERSION}"\n'


def _read_jsonl(log_file: Path) -> list[dict[str, object]]:
    if not log_file.exists():
        return []
    return records(log_file)


def _point_env_at_policy(monkeypatch, tmp_path: Path) -> Path:
    """Write the schema-only policy and point the env at it on loopback."""
    path = write_policy(tmp_path, SCHEMA_ONLY)
    monkeypatch.setenv("CRAWLUTRON_POLICY_FILE", str(path))
    monkeypatch.setenv("CRAWLUTRON_HOST", "127.0.0.1")
    return path


def test_load_configuration_emits_zero_records_and_carries_overrides(tmp_path, monkeypatch) -> None:
    """load_configuration is pure: it carries overrides in the snapshot and logs nothing.
    Killer mutant: restore logging inside load_configuration mutant M9.
    """
    path = write_policy(tmp_path, VALID_POLICY)
    monkeypatch.setenv("CRAWLUTRON_POLICY_FILE", str(path))
    monkeypatch.setenv("CRAWLUTRON_DEFAULT_TIMEOUT_SECONDS", "99")
    log_file = tmp_path / "load.jsonl"
    with service_json_sink(log_file):
        snapshot = load_configuration()
        assert records(log_file) == []
    assert snapshot.policy_file is not None
    assert [(item.env_name, item.file_value) for item in snapshot.overrides] == [
        ("CRAWLUTRON_DEFAULT_TIMEOUT_SECONDS", "12")
    ]


def _secret_policy(monkeypatch, tmp_path) -> tuple[Path, str]:
    secret_dir = tmp_path / "user:secret@example.com"
    secret_dir.mkdir()
    path = write_policy(secret_dir, VALID_POLICY)
    monkeypatch.setenv("CRAWLUTRON_POLICY_FILE", str(path))
    return secret_dir, str(path)


def test_emit_configuration_logs_redacts_path_before_any_sink(monkeypatch, tmp_path) -> None:
    """The emitter itself redacts path in message and extras, before any handler formats it.
    Killer mutant: settings_cache emits the raw path mutant M3.
    """
    _secret_dir, _path = _secret_policy(monkeypatch, tmp_path)
    monkeypatch.setenv("CRAWLUTRON_DEFAULT_TIMEOUT_SECONDS", "99")
    snapshot = load_configuration()
    logger = logging.getLogger("crawlutron.config.settings_cache")
    handler = RecordingHandler()
    saved_level = logger.level
    logger.addHandler(handler)
    logger.setLevel(logging.INFO)
    try:
        emit_configuration_logs(snapshot)
    finally:
        logger.removeHandler(handler)
        logger.setLevel(saved_level)
    assert len(handler.records) == 2
    override, record = handler.records
    assert "secret" not in override.getMessage()
    assert "[REDACTED]" in override.getMessage()
    assert record.getMessage() == "policy_file_loaded"
    policy_file_value = str(record.__dict__["policy_file"])
    assert "secret" not in policy_file_value
    assert policy_file_value == "[REDACTED]"


def test_emit_logs_override_records_before_the_loaded_record(monkeypatch, tmp_path) -> None:
    """emit_configuration_logs writes overrides first, then loaded, paths redacted.
    Killer mutant: emit the loaded record before the overrides mutant M8b.
    """
    secret_dir, _path = _secret_policy(monkeypatch, tmp_path)
    monkeypatch.setenv("CRAWLUTRON_DEFAULT_TIMEOUT_SECONDS", "99")
    monkeypatch.setenv("CRAWLUTRON_ALLOWED_HOSTS", "env.example")
    snapshot = load_configuration()
    log_file = tmp_path / "emit.jsonl"
    with service_json_sink(log_file):
        emit_configuration_logs(snapshot)
    recs = records(log_file)
    messages = [str(record["message"]) for record in recs]
    assert len(recs) == 3, messages
    redacted_path = "[REDACTED]"
    assert messages[0] == (
        f"policy_file_override for CRAWLUTRON_ALLOWED_HOSTS: {redacted_path} sets "
        "CRAWLUTRON_ALLOWED_HOSTS='file.example,sub.example.org', overriding the environment"
    )
    assert messages[1] == (
        f"policy_file_override for CRAWLUTRON_DEFAULT_TIMEOUT_SECONDS: {redacted_path} sets "
        "CRAWLUTRON_DEFAULT_TIMEOUT_SECONDS='12', overriding the environment"
    )
    assert messages[2] == "policy_file_loaded"
    assert recs[0]["level"] == "WARNING" and recs[2]["level"] == "INFO"
    assert recs[2]["policy_file"] == redacted_path
    assert recs[2]["policy_file_sha256"] == hashlib.sha256(VALID_POLICY.encode()).hexdigest()
    assert recs[2]["policy_schema_version"] == POLICY_SCHEMA_VERSION
    assert "secret" not in sink_text(log_file)


def test_create_app_configures_logging_before_emitting_the_loaded_record(tmp_path) -> None:
    """create_app takes the real JSON sink path; emit must run after configure_service_logging.
    Killer mutant: move emit before configure mutant M8 -> line absent because root had no handler.
    """
    policy = load_policy_file(write_policy(tmp_path, SCHEMA_ONLY))
    settings = settings_for(tmp_path)
    log_file = Path(settings.log_file)
    with bare_root_logging():
        app = checked_create_app(settings, policy_file=policy)
    try:
        recs = _read_jsonl(log_file)
    finally:
        asyncio.run(close_app_stores(app))
    assert len(recs) == 1, recs
    record = recs[0]
    assert record["message"] == "policy_file_loaded"
    assert record["level"] == "INFO"
    assert record["logger"] == "crawlutron.config.settings_cache"
    assert record["service"] == "crawlutron"
    assert record["policy_file"] == str(policy.path)
    assert record["policy_file_sha256"] == policy.sha256
    assert record["policy_schema_version"] == POLICY_SCHEMA_VERSION


def test_create_app_without_policy_writes_zero_records(tmp_path) -> None:
    """QUIET: startup with no policy writes no JSON record at all.
    Killer mutant: emit a null loaded record when no policy is configured mutant M21d.
    """
    settings = settings_for(tmp_path)
    log_file = Path(settings.log_file)
    with bare_root_logging():
        app = checked_create_app(settings, policy_file=None)
    try:
        assert _read_jsonl(log_file) == []
    finally:
        asyncio.run(close_app_stores(app))


def test_the_settings_store_configuration_parses_once(monkeypatch, tmp_path) -> None:
    """SettingsStore.configuration memoizes one coherent snapshot and get delegates.
    Killer mutant: parse on every configuration call mutant M21-store.
    """
    path = _point_env_at_policy(monkeypatch, tmp_path)
    store = SettingsStore()
    snapshot = store.configuration()
    assert store.configuration() is snapshot
    assert store.get() is snapshot.settings
    monkeypatch.setenv("CRAWLUTRON_HOST", "0.0.0.0")
    monkeypatch.setenv("CRAWLUTRON_POLICY_FILE", str(tmp_path / "gone.toml"))
    assert store.configuration() is snapshot
    assert snapshot.settings.host == "127.0.0.1"
    assert snapshot.policy_file is not None and snapshot.policy_file.path == path
    install_settings_store(store)
    assert get_cached_configuration() is snapshot
    assert get_cached_settings() is snapshot.settings


def test_the_env_article_rereads_the_environment_every_configuration_call(monkeypatch, tmp_path) -> None:
    """EnvSettingsStore.configuration parses once per call and preserves env re-read semantics.
    Killer mutant: memoize the test article like the production store mutant M21-env.
    """
    _point_env_at_policy(monkeypatch, tmp_path)
    first = get_cached_configuration()
    monkeypatch.setenv("CRAWLUTRON_HOST", "0.0.0.0")
    second = get_cached_configuration()
    assert first is not second
    assert first.settings.host == "127.0.0.1" and second.settings.host == "0.0.0.0"
    assert first.policy_file is not None and second.policy_file is not None
    monkeypatch.setenv("CRAWLUTRON_POLICY_FILE", str(tmp_path / "gone.toml"))
    with pytest.raises(PolicyFileRefusal):
        get_cached_configuration()


@pytest.mark.parametrize("env_value", ["  {valid}  ", "\t{valid}\n"], ids=["spaces", "tabs"])
def test_padded_env_policy_paths_load_identically(monkeypatch, tmp_path, env_value: str) -> None:
    """Padded env policy paths strip through the one resolver and load the same file.
    Killer mutant: bypass resolve_policy_path in _configured_policy_file mutant M15.
    """
    path = write_policy(tmp_path, SCHEMA_ONLY)
    monkeypatch.setenv("CRAWLUTRON_POLICY_FILE", env_value.format(valid=path))
    snapshot = load_configuration()
    assert snapshot.policy_file is not None
    assert snapshot.policy_file.path == Path(path)


def test_padded_env_missing_path_refuses_with_the_trimmed_name(monkeypatch, tmp_path) -> None:
    """A padded missing env path refusal names the trimmed path, never padded text.
    Killer mutant: bypass the resolver so the raw padded path is named mutant M15.
    """
    missing = tmp_path / "gone.toml"
    monkeypatch.setenv("CRAWLUTRON_POLICY_FILE", f"  {missing}  ")
    with pytest.raises(PolicyFileRefusal) as caught:
        load_configuration()
    assert str(caught.value) == (
        f"policy_file_missing: {missing}: policy file not found; point CRAWLUTRON_POLICY_FILE "
        "at an existing policy.toml or unset it"
    )
    assert "secret" not in str(caught.value)


def test_padded_env_url_shaped_path_redacts_after_trimming(monkeypatch) -> None:
    """A padded URL-shaped env path is trimmed then redacted in the refusal.
    Killer mutant: bypass resolve_policy_path mutant M15.
    """
    monkeypatch.setenv("CRAWLUTRON_POLICY_FILE", "  https://user:secret@example.com/policy.toml  ")
    with pytest.raises(PolicyFileRefusal) as caught:
        load_configuration()
    assert str(caught.value) == (
        "policy_file_missing: [REDACTED] policy file not found; "
        "point CRAWLUTRON_POLICY_FILE at an existing policy.toml or unset it"
    )


def test_service_policy_flag_publishes_the_trimmed_path(monkeypatch, tmp_path) -> None:
    """The service --policy flag trims through resolve_policy_path into the env home.
    Killer mutant: drop the strip in resolve_policy_path mutant M15.
    """
    from crawlutron.config.env import get_env_text
    from crawlutron_service import __main__ as service_main

    for name in ("CRAWLUTRON_WORKERS", "CRAWLUTRON_HOST", "CRAWLUTRON_LOG_LEVEL", "CRAWLUTRON_POLICY_FILE"):
        monkeypatch.delenv(name, raising=False)
    path = write_policy(tmp_path, SCHEMA_ONLY)
    recorded: dict[str, object] = {}
    monkeypatch.setattr(service_main.uvicorn, "run", lambda app, *a, **k: recorded.update(app=app, **k))
    assert service_main.main(["--policy", f"  {path}  "]) == 0
    assert recorded["app"]
    assert get_env_text("CRAWLUTRON_POLICY_FILE") == str(path)
    assert get_cached_settings().default_timeout_seconds == 30


async def _fresh(tmp_path: Path, settings: CrawlerSettings, policy_file=None):
    app = checked_create_app(settings, policy_file=policy_file)
    app.state.shutdown_event = asyncio.Event()
    return app


_QUIET_CRAWL = {
    "url": "http://127.0.0.1:1/x",
    "policy": {
        "strategies": ["HTTP_DECLARED_CRAWLER"],
        "limits": {"timeout_seconds": 1, "max_retries": 0, "respect_robots": False},
    },
}


async def _discovery_json(client) -> tuple[dict[str, object], dict[str, object]]:
    well = (await client.get("/.well-known/crawler-service")).json()
    caps = (await client.get("/v1/capabilities")).json()
    assert isinstance(well, dict) and isinstance(caps, dict)
    return well, caps


async def _post_quiet_crawl(client):
    response = await client.post("/v1/crawl", json=_QUIET_CRAWL)
    assert response.status_code == 200, response.text
    return response


async def test_post_start_env_mutation_does_not_change_the_app_snapshot(tmp_path, monkeypatch) -> None:
    """After startup, env changes do not alter settings, discovery or crawl envelopes.
    Killer mutant: read the global store per request mutants M10 and M11.
    """
    policy = load_policy_file(write_policy(tmp_path, SCHEMA_ONLY))
    settings = settings_for(tmp_path, default_timeout_seconds="17")
    app = await _fresh(tmp_path, settings, policy_file=policy)
    try:
        async with serve(app) as client:
            monkeypatch.setenv("CRAWLUTRON_POLICY_FILE", str(tmp_path / "gone.toml"))
            monkeypatch.setenv("CRAWLUTRON_DEFAULT_TIMEOUT_SECONDS", "99")
            well, caps = await _discovery_json(client)
            assert well["policy_file_sha256"] == policy.sha256
            assert caps["policy_file_sha256"] == policy.sha256
            limits = caps["default_limits"]
            assert isinstance(limits, dict) and limits["timeout_seconds"] == 17
            response = await _post_quiet_crawl(client)
            assert response.json()["policy_file_sha256"] == policy.sha256
    finally:
        await close_app_stores(app)


async def test_explicit_settings_with_a_hostile_ambient_policy_never_read_the_store(
    tmp_path, monkeypatch
) -> None:
    """Explicit settings create an explicit snapshot without touching the ambient store.
    Killer mutant: fall back to get_cached_configuration for an explicit settings app mutant M10.
    """
    monkeypatch.setenv("CRAWLUTRON_POLICY_FILE", "https://user:secret@example.com/policy.toml")
    settings = settings_for(tmp_path)
    app = await _fresh(tmp_path, settings)
    try:
        assert app.state.configuration.policy_file is None
        assert app.state.configuration.settings is settings
        assert app.state.crawler_settings is settings
        async with serve(app) as client:
            well = await client.get("/.well-known/crawler-service")
            caps = await client.get("/v1/capabilities")
            assert b'"policy_file_sha256"' not in well.content
            assert b'"policy_file_sha256"' not in caps.content
            response = await _post_quiet_crawl(client)
            assert "policy_file_sha256" not in response.json()
    finally:
        await close_app_stores(app)


async def test_explicit_policy_file_sets_the_snapshot_and_discovery_exact_sha(tmp_path) -> None:
    """create_app(policy_file=...) threads that exact file into app.state and discovery.
    Killer mutant: ignore the explicit policy_file argument mutant M21c.
    """
    policy = load_policy_file(write_policy(tmp_path, SCHEMA_ONLY))
    settings = settings_for(tmp_path)
    app = await _fresh(tmp_path, settings, policy_file=policy)
    try:
        assert app.state.configuration.policy_file is policy
        async with serve(app) as client:
            well, caps = await _discovery_json(client)
            assert well["policy_file_sha256"] == policy.sha256
            assert caps["policy_file_sha256"] == policy.sha256
    finally:
        await close_app_stores(app)


def test_create_app_both_given_merges_policy_file_over_explicit_settings(monkeypatch, tmp_path) -> None:
    """Both create_app arguments merge file keys over explicit settings and record overrides.
    Killer mutant: skip the file merge when explicit settings are given mutant M23.
    """
    text = f'schema_version = "{POLICY_SCHEMA_VERSION}"\n[limits]\ntimeout_seconds = 12\n'
    policy = load_policy_file(write_policy(tmp_path, text))
    monkeypatch.setenv("CRAWLUTRON_DEFAULT_TIMEOUT_SECONDS", "77")
    monkeypatch.setenv("CRAWLUTRON_ALLOWED_HOSTS", "ambient.example")
    settings = settings_for(tmp_path, default_timeout_seconds="99", allowed_hosts="explicit.example")
    with bare_root_logging():
        app = checked_create_app(settings, policy_file=policy)
    try:
        snapshot = app.state.configuration
        assert snapshot.policy_file is policy
        assert snapshot.settings.default_timeout_seconds == 12
        assert snapshot.settings.allowed_hosts == "explicit.example"
        assert [(item.env_name, item.file_value) for item in snapshot.overrides] == [
            ("CRAWLUTRON_DEFAULT_TIMEOUT_SECONDS", "12")
        ]
        assert app.state.crawler_settings is snapshot.settings
    finally:
        asyncio.run(close_app_stores(app))


def test_create_app_without_settings_but_with_policy_merges_the_env_coherently(monkeypatch, tmp_path) -> None:
    """create_app(settings=None, policy_file=loaded) builds the coherent merged snapshot.
    Killer mutant: build an empty-settings snapshot instead of configuration_from_policy M22.
    """
    path = write_policy(tmp_path, VALID_POLICY)
    monkeypatch.setenv("CRAWLUTRON_CACHE_DIR", str(tmp_path / "cache"))
    monkeypatch.setenv("CRAWLUTRON_LOG_FILE", str(tmp_path / "logs" / "crawlutron.jsonl"))
    monkeypatch.setenv("CRAWLUTRON_DEFAULT_TIMEOUT_SECONDS", "99")
    policy = load_policy_file(path)
    with bare_root_logging():
        app = checked_create_app_from_env(policy_file=policy)
    try:
        snapshot = app.state.configuration
        assert snapshot.policy_file is policy
        assert snapshot.settings.default_timeout_seconds == 12
        assert [(item.env_name, item.file_value) for item in snapshot.overrides] == [
            ("CRAWLUTRON_DEFAULT_TIMEOUT_SECONDS", "12")
        ]
    finally:
        asyncio.run(close_app_stores(app))


def test_audit_loads_the_policy_file_exactly_once(monkeypatch, tmp_path) -> None:
    """The audit report reads the configured policy file once, not once per section.
    Killer mutant: load the policy file a second time for the audit row mutant M14.
    """
    from crawlutron import deployment_audit
    from crawlutron.config import policy_file as policy_file_module

    path = write_policy(tmp_path, SCHEMA_ONLY)
    monkeypatch.setenv("CRAWLUTRON_POLICY_FILE", str(path))
    original = policy_file_module.read_bytes
    calls: list[object] = []

    def _counting(target):
        calls.append(target)
        return original(target)

    monkeypatch.setattr(policy_file_module, "read_bytes", _counting)
    report = deployment_audit.audit_report()
    assert calls == [path]
    policy_row = report["policy_file"]
    assert isinstance(policy_row, dict) and policy_row["status"] == "loaded"
