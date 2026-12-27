"""Deferred configuration diagnostics: parse purity, census after sink, and ordering."""

from __future__ import annotations

from crawlutron.config.env_census import warn_unknown_env_names
from crawlutron.config.settings_cache import emit_configuration_logs, load_configuration
from crawlutron.models.crawl_policy import POLICY_SCHEMA_VERSION
from tests._log_sink import records, service_json_sink
from tests._policy_file_cases import VALID_POLICY, write_policy

SCHEMA_ONLY = f'schema_version = "{POLICY_SCHEMA_VERSION}"\n'


def _clean_policy_env(monkeypatch) -> None:
    for name in (
        "CRAWLUTRON_POLICY_FILE",
        "CRAWLUTRON_DEFAULT_TIMEOUT_SECONDS",
        "CRAWLUTRON_NOT_A_REAL_KNOB",
    ):
        monkeypatch.delenv(name, raising=False)


def _emit_messages(log_file, snapshot) -> list[str]:
    with service_json_sink(log_file):
        emit_configuration_logs(snapshot)
    return [str(record["message"]) for record in records(log_file)]


def test_no_policy_configuration_is_pure_with_hostile_env(monkeypatch, tmp_path) -> None:
    """No-policy parsing emits zero records; warnings and the census replay after the sink.
    Killer mutant: call from_mapping() without a mapping so census and parse warn pre-sink mutant M9b.
    """
    _clean_policy_env(monkeypatch)
    monkeypatch.setenv("CRAWLUTRON_NOT_A_REAL_KNOB", "1")
    monkeypatch.setenv("CRAWLUTRON_DEFAULT_TIMEOUT_SECONDS", "soon")
    log_file = tmp_path / "pure-no-policy.jsonl"
    with service_json_sink(log_file):
        snapshot = load_configuration()
        assert records(log_file) == []
    assert snapshot.policy_file is None
    assert snapshot.settings.default_timeout_seconds == 30
    assert snapshot.unknown_env_names == ("CRAWLUTRON_NOT_A_REAL_KNOB",)
    assert [item.message for item in snapshot.diagnostics] == ["invalid_int_env"]
    messages = _emit_messages(log_file, snapshot)
    assert messages == [
        "invalid_int_env",
        "unknown_env_key for CRAWLUTRON_NOT_A_REAL_KNOB: no reader consumes it, so the value is ignored",
    ]


def test_policy_loaded_configuration_is_pure_and_census_follows_census_then_override_then_loaded(
    monkeypatch, tmp_path
) -> None:
    """Policy-loaded parsing emits zero records; emit orders census, override, loaded.
    Killer mutant: emit records before configuring the sink mutant M8 or omit the census mutant M9c.
    """
    _clean_policy_env(monkeypatch)
    path = write_policy(tmp_path, VALID_POLICY)
    monkeypatch.setenv("CRAWLUTRON_POLICY_FILE", str(path))
    monkeypatch.setenv("CRAWLUTRON_DEFAULT_TIMEOUT_SECONDS", "99")
    monkeypatch.setenv("CRAWLUTRON_NOT_A_REAL_KNOB", "1")
    log_file = tmp_path / "pure-loaded.jsonl"
    with service_json_sink(log_file):
        snapshot = load_configuration()
        assert records(log_file) == []
    assert snapshot.policy_file is not None
    assert (snapshot.unknown_env_names, snapshot.diagnostics) == (("CRAWLUTRON_NOT_A_REAL_KNOB",), ())
    messages = _emit_messages(log_file, snapshot)
    assert messages[0].startswith("unknown_env_key for CRAWLUTRON_NOT_A_REAL_KNOB")
    assert messages[1].startswith("policy_file_override for CRAWLUTRON_DEFAULT_TIMEOUT_SECONDS")
    assert messages[2] == "policy_file_loaded"
    all_messages = _emit_messages(log_file, snapshot)
    assert sum(message.startswith("unknown_env_key") for message in all_messages) == 1


def test_clean_env_emits_nothing_on_both_arms(monkeypatch, tmp_path) -> None:
    """QUIET: a clean environment with no policy writes zero records through load and emit.
    Killer mutant: emit a census or loaded record for a clean configuration mutant M21d.
    """
    _clean_policy_env(monkeypatch)
    log_file = tmp_path / "clean.jsonl"
    with service_json_sink(log_file):
        snapshot = load_configuration()
        emit_configuration_logs(snapshot)
    assert records(log_file) == []
    assert snapshot.diagnostics == ()
    assert snapshot.unknown_env_names == ()


def test_entry_point_census_already_reporting_prevents_a_duplicate_sink_record(monkeypatch, tmp_path) -> None:
    """Entry-point census semantics: a name reported once is not reported again by emit.
    Killer mutant: drop the reported guard so emit duplicates the census record mutant M9d.
    """
    _clean_policy_env(monkeypatch)
    monkeypatch.setenv("CRAWLUTRON_NOT_A_REAL_KNOB", "1")
    assert warn_unknown_env_names() == ("CRAWLUTRON_NOT_A_REAL_KNOB",)
    snapshot = load_configuration()
    assert snapshot.unknown_env_names == ("CRAWLUTRON_NOT_A_REAL_KNOB",)
    log_file = tmp_path / "already.jsonl"
    with service_json_sink(log_file):
        emit_configuration_logs(snapshot)
    assert records(log_file) == []
