"""Policy file adapter: settings precedence, override log, wire tier, and startup exit 2."""

from __future__ import annotations

from pathlib import Path

import pytest
import uvicorn

from crawlutron.admission.payload_helpers import payload_policy
from crawlutron.admission.policy import PolicyTier, read_policy, validate_wire_policy
from crawlutron.config.env import get_env_text
from crawlutron.config.settings import CrawlerSettings
from crawlutron.config.settings_cache import SettingsStore, emit_configuration_logs, get_cached_settings
from crawlutron.models.crawl_policy import CrawlPolicy
from crawlutron.models.crawl_request import CrawlRequest
from crawlutron.models.job_create_request import JobCreateRequest
from crawlutron.service.job_frontier import job_engine_payload
from crawlutron.storage.job_store import CrawlJobState, FrontierEntry
from crawlutron_service import __main__ as service_main
from safe_url.host_policy import HostPolicy, host_policy_reason
from tests._log_sink import records, service_json_sink
from tests._policy_factories import canonical
from tests._policy_factories import job_store as make_job_store
from tests._policy_file_cases import VALID_POLICY, write_policy


def _use_policy(monkeypatch, tmp_path, text: str = VALID_POLICY) -> Path:
    path = write_policy(tmp_path, text)
    monkeypatch.setenv("CRAWLUTRON_POLICY_FILE", str(path))
    return path


def _overrides(records_: list[dict[str, object]]) -> list[str]:
    return [str(record["message"]) for record in records_ if "policy_file_override" in str(record["message"])]


def _configured_logs(monkeypatch, tmp_path) -> tuple[CrawlerSettings, list[dict[str, object]]]:
    snapshot = SettingsStore().configuration()
    log_file = tmp_path / "override.jsonl"
    with service_json_sink(log_file):
        emit_configuration_logs(snapshot)
        return snapshot.settings, records(log_file)


def _file_tier(monkeypatch, tmp_path) -> PolicyTier:
    _use_policy(monkeypatch, tmp_path)
    monkeypatch.delenv("CRAWLUTRON_RESPECT_ROBOTS", raising=False)
    return PolicyTier.from_settings(SettingsStore().get())


def _assert_file_tier_limits(policy: CrawlPolicy) -> None:
    assert policy.limits.timeout_seconds == 12
    assert policy.limits.max_retries == 2
    assert policy.limits.respect_robots is False


def _capture_uvicorn(monkeypatch) -> dict[str, object]:
    recorded: dict[str, object] = {}
    monkeypatch.setattr(
        uvicorn, "run", lambda app, *args, **kwargs: recorded.update(args=args, app=app, **kwargs)
    )
    return recorded


def _clean_service_env(monkeypatch) -> None:
    for name in ("CRAWLUTRON_WORKERS", "CRAWLUTRON_HOST", "CRAWLUTRON_LOG_LEVEL"):
        monkeypatch.delenv(name, raising=False)


@pytest.mark.parametrize("env_value", [None, "   "], ids=["unset", "blank"])
def test_unset_or_blank_policy_file_keeps_the_env_only_reading_quiet(
    monkeypatch, tmp_path, env_value: str | None
) -> None:
    """QUIET: unset or blank CRAWLUTRON_POLICY_FILE is a passthrough, not a missing path.
    Killer mutant: emit a record even with no policy loaded mutant M21d.
    """
    if env_value is None:
        monkeypatch.delenv("CRAWLUTRON_POLICY_FILE", raising=False)
    else:
        monkeypatch.setenv("CRAWLUTRON_POLICY_FILE", env_value)
    monkeypatch.setenv("CRAWLUTRON_DEFAULT_TIMEOUT_SECONDS", "9")
    settings, recs = _configured_logs(monkeypatch, tmp_path)
    assert settings.default_timeout_seconds == 9
    assert _overrides(recs) == []
    assert recs == []


def test_the_file_supplies_keys_the_environment_leaves_unset(monkeypatch, tmp_path) -> None:
    """QUIET: a file declaring only unset keys lands them with no override log.
    Killer mutant: record every file key as an override mutant M21-ov.
    """
    _use_policy(monkeypatch, tmp_path)
    monkeypatch.delenv("CRAWLUTRON_DEFAULT_TIMEOUT_SECONDS", raising=False)
    monkeypatch.delenv("CRAWLUTRON_RESPECT_ROBOTS", raising=False)
    settings, recs = _configured_logs(monkeypatch, tmp_path)
    assert settings.default_timeout_seconds == 12
    assert settings.default_max_retries == 2
    assert settings.respect_robots is False
    assert _overrides(recs) == []


def test_the_production_store_reads_the_policy_file(monkeypatch, tmp_path) -> None:
    """SettingsStore.get is the one merge chokepoint before from_mapping."""
    _use_policy(monkeypatch, tmp_path)
    settings = SettingsStore().get()
    assert settings.default_timeout_seconds == 12
    assert settings.default_max_retries == 2


def test_the_cached_settings_door_sees_the_policy_file_too(monkeypatch, tmp_path) -> None:
    """The test article's re-reading store shares the one settings-from-environment door."""
    _use_policy(monkeypatch, tmp_path)
    settings = get_cached_settings()
    assert settings.default_timeout_seconds == 12
    assert settings.allowed_hosts == "file.example,sub.example.org"


def test_file_wins_over_env_and_logs_the_override_once_by_name(monkeypatch, tmp_path) -> None:
    """Precedence: file > env; each overridden key is named once with its env home."""
    _use_policy(monkeypatch, tmp_path)
    monkeypatch.setenv("CRAWLUTRON_DEFAULT_TIMEOUT_SECONDS", "99")
    monkeypatch.setenv("CRAWLUTRON_ALLOWED_HOSTS", "env.example")
    monkeypatch.delenv("CRAWLUTRON_DEFAULT_MAX_RETRIES", raising=False)
    settings, recs = _configured_logs(monkeypatch, tmp_path)
    assert settings.default_timeout_seconds == 12
    assert settings.allowed_hosts == "file.example,sub.example.org"
    lines = _overrides(recs)
    assert len(lines) == 2, lines
    joined = "\n".join(lines)
    assert "CRAWLUTRON_DEFAULT_TIMEOUT_SECONDS" in joined
    assert "CRAWLUTRON_ALLOWED_HOSTS" in joined
    assert "policy.toml" in joined
    assert recs[-1]["message"] == "policy_file_loaded"


def test_a_file_value_equal_to_env_is_quiet(monkeypatch, tmp_path) -> None:
    """QUIET: the file naming the env's own value is not an override and logs nothing.
    Killer mutant: record every file key as an override mutant M21-ov.
    """
    _use_policy(monkeypatch, tmp_path, 'schema_version = "2026-06-23"\n[limits]\ntimeout_seconds = 30\n')
    monkeypatch.setenv("CRAWLUTRON_DEFAULT_TIMEOUT_SECONDS", "30")
    settings, recs = _configured_logs(monkeypatch, tmp_path)
    assert settings.default_timeout_seconds == 30
    assert _overrides(recs) == []


def test_env_survives_for_keys_the_file_does_not_name(monkeypatch, tmp_path) -> None:
    """Precedence: env fills what the file omits; the file wins only where it speaks."""
    _use_policy(monkeypatch, tmp_path)
    monkeypatch.setenv("CRAWLUTRON_PER_DOMAIN_DELAY_MS", "750")
    monkeypatch.setenv("CRAWLUTRON_DEFAULT_TIMEOUT_SECONDS", "99")
    settings = SettingsStore().get()
    assert settings.default_timeout_seconds == 12
    assert settings.per_domain_delay_ms == 750


def test_the_wire_request_policy_outranks_the_file_tier(monkeypatch, tmp_path) -> None:
    """Precedence: wire request policy > file > env > omitted defaults, through the one tier."""
    _use_policy(monkeypatch, tmp_path)
    monkeypatch.setenv("CRAWLUTRON_DEFAULT_TIMEOUT_SECONDS", "99")
    settings = SettingsStore().get()
    tier = PolicyTier.from_settings(settings)
    assert tier.timeout_seconds == 12
    assert tier.max_retries == 2
    omitted = validate_wire_policy({}, tier)
    assert omitted.limits.timeout_seconds == 12
    assert omitted.limits.max_retries == 2
    stated = validate_wire_policy({"limits": {"timeout_seconds": 7, "max_retries": 1}}, tier)
    assert stated.limits.timeout_seconds == 7
    assert stated.limits.max_retries == 1


def test_the_file_drives_host_policy_and_robots_through_settings(monkeypatch, tmp_path) -> None:
    """The decision objects do not change: file values land on settings and feed HostPolicy."""
    _use_policy(monkeypatch, tmp_path)
    settings = SettingsStore().get()
    policy = HostPolicy.from_settings(settings)
    assert host_policy_reason("file.example", policy=policy) is None
    assert host_policy_reason("denied.example", policy=policy) == "host_denied"
    assert host_policy_reason("other.example", policy=policy) == "host_not_allowed"
    assert policy.ports.reason(8443) is None
    assert policy.ports.reason(6379) == "port_denied"
    assert settings.respect_robots is False


def test_the_file_robots_respect_reaches_the_omitted_wire_policy(monkeypatch, tmp_path) -> None:
    """RED: a file's robots.respect=false must fill an omitted wire limits.respect_robots."""
    tier = _file_tier(monkeypatch, tmp_path)
    omitted = validate_wire_policy({}, tier)
    assert omitted.limits.respect_robots is False
    assert tier.respect_robots is False


def test_a_stated_wire_respect_robots_outranks_the_file_tier(monkeypatch, tmp_path) -> None:
    """Precedence: a caller's wire limits.respect_robots stays as stated over the file tier."""
    tier = _file_tier(monkeypatch, tmp_path)
    stated = validate_wire_policy({"limits": {"respect_robots": True}}, tier)
    assert stated.limits.respect_robots is True


def test_policy_tier_model_defaults_respect_robots_is_the_model_default() -> None:
    """RED: no deployment opinion resolves respect_robots from CrawlPolicyLimits itself."""
    assert PolicyTier.model_defaults().respect_robots is True


def test_no_file_or_env_keeps_the_omitted_wire_respect_robots_true(monkeypatch) -> None:
    """QUIET: with no file and no env knob, an omitted wire respect_robots stays True."""
    monkeypatch.delenv("CRAWLUTRON_POLICY_FILE", raising=False)
    monkeypatch.delenv("CRAWLUTRON_RESPECT_ROBOTS", raising=False)
    tier = PolicyTier.from_settings(SettingsStore().get())
    assert validate_wire_policy({}, tier).limits.respect_robots is True


def test_a_file_respect_robots_equal_to_env_is_quiet(monkeypatch, tmp_path) -> None:
    """QUIET: robots.respect naming the env's own value logs no override.
    Killer mutant: record every file key as an override mutant M21-ov.
    """
    text = 'schema_version = "2026-06-23"\n[robots]\nrespect = true\n'
    _use_policy(monkeypatch, tmp_path, text)
    monkeypatch.setenv("CRAWLUTRON_RESPECT_ROBOTS", "true")
    settings, recs = _configured_logs(monkeypatch, tmp_path)
    assert settings.respect_robots is True
    assert _overrides(recs) == []


def test_file_robots_respect_false_overrides_env_true_with_one_log_line(monkeypatch, tmp_path) -> None:
    """P3: the file's robots.respect=false wins over env true and names env exactly once."""
    _use_policy(monkeypatch, tmp_path)
    monkeypatch.setenv("CRAWLUTRON_RESPECT_ROBOTS", "true")
    monkeypatch.delenv("CRAWLUTRON_DEFAULT_TIMEOUT_SECONDS", raising=False)
    monkeypatch.delenv("CRAWLUTRON_DEFAULT_MAX_RETRIES", raising=False)
    settings, recs = _configured_logs(monkeypatch, tmp_path)
    assert settings.respect_robots is False
    lines = _overrides(recs)
    assert len(lines) == 1, lines
    assert "CRAWLUTRON_RESPECT_ROBOTS" in lines[0]
    assert "policy.toml" in lines[0]


def test_the_crawl_door_applies_the_file_tier_to_omitted_wire_limits(monkeypatch, tmp_path) -> None:
    """P0 door: model materialization must not shadow the file tier at /v1/crawl."""
    tier = _file_tier(monkeypatch, tmp_path)
    request = CrawlRequest.model_validate({"url": "https://example.com/"})
    policy = payload_policy(request, tier)
    _assert_file_tier_limits(policy)


def test_the_crawl_door_keeps_stated_wire_limits_over_the_file_tier(monkeypatch, tmp_path) -> None:
    """QUIET: caller-stated wire limits survive payload_policy over the file tier."""
    tier = _file_tier(monkeypatch, tmp_path)
    request = CrawlRequest.model_validate(
        {
            "url": "https://example.com/",
            "policy": {"limits": {"timeout_seconds": 7, "max_retries": 1, "respect_robots": True}},
        }
    )
    policy = payload_policy(request, tier)
    assert policy.limits.timeout_seconds == 7
    assert policy.limits.max_retries == 1
    assert policy.limits.respect_robots is True


def test_the_jobs_door_applies_the_file_tier_to_an_omitted_policy(monkeypatch, tmp_path) -> None:
    """P1 /v1/jobs: JobCreateRequest.policy is a model; its omitted limits take the file tier."""
    tier = _file_tier(monkeypatch, tmp_path)
    payload = JobCreateRequest.model_validate({"root_url": "https://example.com/"})
    policy = read_policy(payload.policy, tier)
    _assert_file_tier_limits(policy)


def test_a_stored_job_policy_reads_the_file_tier(monkeypatch, tmp_path) -> None:
    """P1 stored row: the write edge resolves omitted limits so the read edge sees the tier."""
    tier = _file_tier(monkeypatch, tmp_path)
    store = make_job_store(tmp_path / "jobs.db", tier=tier)
    payload = JobCreateRequest.model_validate({"root_url": "https://example.com/"})
    job = store.create("https://example.com/", payload.policy)
    loaded = store.load(job.job_id)
    try:
        assert loaded is not None
        _assert_file_tier_limits(loaded.policy)
    finally:
        store.close()


def test_resuming_a_job_applies_the_file_tier(monkeypatch, tmp_path) -> None:
    """P1 resume: job_engine_payload resolves a model policy's omitted limits from the tier."""
    tier = _file_tier(monkeypatch, tmp_path)
    payload = JobCreateRequest.model_validate({"root_url": "https://example.com/"})
    job = CrawlJobState(job_id="resume-1", policy=payload.policy, tier=tier)
    batch = [FrontierEntry(url=canonical("https://example.com/"), depth=0)]
    resumed = job_engine_payload(job, batch)
    _assert_file_tier_limits(resumed.policy)


def test_an_unknown_env_var_does_not_break_file_loading(monkeypatch, tmp_path) -> None:
    """The merged mapping carries recognized field keys only, so ambient env is not refused."""
    _use_policy(monkeypatch, tmp_path)
    monkeypatch.setenv("CRAWLUTRON_NOT_A_REAL_KNOB", "1")
    monkeypatch.setenv("UNRELATED_SHELL_VARIABLE", "x")
    settings = SettingsStore().get()
    assert settings.default_timeout_seconds == 12


def _startup_refusal(
    monkeypatch, capsys, tmp_path, *, text: str | None = None, path: str | None = None
) -> str:
    _clean_service_env(monkeypatch)
    if path is not None:
        monkeypatch.setenv("CRAWLUTRON_POLICY_FILE", path)
    else:
        _use_policy(monkeypatch, tmp_path, VALID_POLICY if text is None else text)
    recorded = _capture_uvicorn(monkeypatch)
    assert service_main.main([]) == 2
    assert recorded == {}
    return capsys.readouterr().err


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ('schema_version = "1999-01-01"\n', "policy_file_schema_refusal:"),
        ("schema_version = [\n", "policy_file_parse_error:"),
        ('schema_version = "2026-06-23"\n[limits]\ntimeout_seconds = 0\n', "policy_file_bound_refusal:"),
        (
            'schema_version = "2026-06-23"\n[hosts]\nalowed = ["example.com"]\n',
            "policy_file_schema_refusal:",
        ),
    ],
    ids=["stale-schema", "malformed", "out-of-range", "unknown-key"],
)
def test_service_startup_refuses_bad_policy_files_with_exit_two(
    monkeypatch, capsys, tmp_path, text: str, expected: str
) -> None:
    """Startup refuses before serving, naming the reason token and exiting 2 like bind_posture.
    Killer mutant: drop the service startup PolicyFileRefusal catch.
    """
    error = _startup_refusal(monkeypatch, capsys, tmp_path, text=text)
    assert error.startswith(f"crawlutron-service: {expected}")
    assert "Traceback" not in error


def test_service_startup_refuses_a_yaml_name_with_the_rename_remedy(monkeypatch, capsys, tmp_path) -> None:
    """A policy.yml path refuses startup naming the TOML rename, never guessing YAML.
    Killer mutant: loader accepts a .yml suffix instead of refusing with a rename remedy.
    """
    path = write_policy(tmp_path, VALID_POLICY, name="policy.yml")
    error = _startup_refusal(monkeypatch, capsys, tmp_path, path=str(path))
    assert error.startswith("crawlutron-service: policy_file_schema_refusal:")
    assert "rename " in error and ".toml" in error
    assert "Traceback" not in error


def test_service_startup_refuses_a_missing_policy_file_with_exit_two(monkeypatch, capsys, tmp_path) -> None:
    """A named-but-missing CRAWLUTRON_POLICY_FILE is the missing refusal at startup, exit 2."""
    error = _startup_refusal(monkeypatch, capsys, tmp_path, path=str(tmp_path / "gone.toml"))
    assert error.startswith("crawlutron-service: policy_file_missing:")
    assert "gone.toml" in error


def test_service_startup_serves_with_a_valid_policy_file(monkeypatch, tmp_path) -> None:
    """A valid policy file reaches the served settings and uvicorn starts normally."""
    _clean_service_env(monkeypatch)
    _use_policy(monkeypatch, tmp_path)
    recorded = _capture_uvicorn(monkeypatch)
    assert service_main.main([]) == 0
    assert recorded["app"]
    assert get_cached_settings().default_timeout_seconds == 12


def test_the_policy_flag_publishes_the_env_and_reaches_settings(monkeypatch, tmp_path) -> None:
    """--policy is the flag spelling of CRAWLUTRON_POLICY_FILE; it reaches forked workers too."""
    _clean_service_env(monkeypatch)
    monkeypatch.delenv("CRAWLUTRON_POLICY_FILE", raising=False)
    path = write_policy(tmp_path)
    recorded = _capture_uvicorn(monkeypatch)
    assert service_main.main(["--policy", str(path)]) == 0
    assert recorded["app"]
    assert get_env_text("CRAWLUTRON_POLICY_FILE") == str(path)
    assert get_cached_settings().default_timeout_seconds == 12


def test_the_policy_flag_refuses_a_bad_file_with_exit_two(monkeypatch, capsys, tmp_path) -> None:
    """A bad file named by --policy refuses startup with exit 2 before serving."""
    _clean_service_env(monkeypatch)
    monkeypatch.delenv("CRAWLUTRON_POLICY_FILE", raising=False)
    path = write_policy(tmp_path, 'schema_version = "1999-01-01"\n')
    recorded = _capture_uvicorn(monkeypatch)
    assert service_main.main(["--policy", str(path)]) == 2
    assert recorded == {}
    assert capsys.readouterr().err.startswith("crawlutron-service: policy_file_schema_refusal:")
