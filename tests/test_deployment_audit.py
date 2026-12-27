"""Deployment audit: a configuration-only projection citing the invariants it projects."""

from __future__ import annotations

import hashlib
import importlib
import logging

import pytest

from crawlutron.config.env_reader_keys import RECOGNIZED_ENV_NAMES
from crawlutron.config.policy_file import process_hatches
from crawlutron.config.settings import setting_field_keys
from crawlutron.deployment_audit import audit_report
from crawlutron.safety.json_safe import dump_json
from crawlutron.vocabulary.limits import DEFAULT_MAX_CONTENT_LENGTH_BYTES, MAX_CONTENT_LENGTH_BYTES
from tests._audit_cases import INVALID_SECRET_CASES, MALFORMED_PORT_KNOBS, clean_audit_env
from tests._policy_file_cases import VALID_POLICY, use_policy


def _clean_env(monkeypatch) -> None:
    clean_audit_env(monkeypatch)


def _check(report: dict[str, object], name: str) -> dict[str, object]:
    rows = report["checks"]
    assert isinstance(rows, list)
    match = next(row for row in rows if row["name"] == name)
    assert isinstance(match, dict)
    return match


def _checks(report: dict[str, object]) -> list[dict[str, object]]:
    rows = report["checks"]
    assert isinstance(rows, list)
    return rows


def _row_knobs(row: dict[str, object]) -> list[str]:
    knobs = row["knobs"]
    assert isinstance(knobs, list)
    return [str(knob) for knob in knobs]


def _policy_report(monkeypatch, tmp_path, text: str):
    path = use_policy(monkeypatch, tmp_path, text)
    report = audit_report()
    info = report["policy_file"]
    assert isinstance(info, dict)
    return path, report, info


def test_default_report_projects_roster_checks_and_verdict(monkeypatch) -> None:
    _clean_env(monkeypatch)
    report = audit_report()
    assert report["report"] == "crawlutron-audit-v1"
    assert report["signed"] is False
    assert report["signature"] is None
    assert str(report["scope"]).startswith("configuration-only")
    assert report["allow_private_targets"] is False
    assert report["verdict"] == "PASS"
    roster = report["operator_roster"]
    assert isinstance(roster, dict)
    expected = set(RECOGNIZED_ENV_NAMES) | set(process_hatches().values())
    assert roster["count"] == len(expected)
    assert roster["names"] == sorted(expected)
    assert roster["hatches"] == dict(process_hatches())
    assert process_hatches()
    for name in (
        "ssrf_private_targets",
        "decompression_cap",
        "policy_file",
        "operator_roster",
        "secret_redaction",
        "host_policy",
        "robots_policy",
    ):
        assert _check(report, name)["status"] == "ok", name
    settings = report["settings"]
    assert isinstance(settings, dict)
    assert settings["allowed_hosts"] == ""


def test_roster_is_not_derivable_from_settings_fields_alone(monkeypatch) -> None:
    _clean_env(monkeypatch)
    roster = audit_report()["operator_roster"]
    assert isinstance(roster, dict)
    names = set(roster["names"])
    fields = setting_field_keys()
    assert "CRAWLUTRON_WORKERS" in names
    assert "CRAWLUTRON_WORKERS" not in fields
    assert names - fields


def test_policy_file_path_and_sha256_are_projected(monkeypatch, tmp_path) -> None:
    _clean_env(monkeypatch)
    path, report, info = _policy_report(monkeypatch, tmp_path, VALID_POLICY)
    assert info["status"] == "loaded"
    assert info["path"] == str(path)
    assert info["sha256"] == hashlib.sha256(VALID_POLICY.encode("utf-8")).hexdigest()
    assert info["schema_version"]
    assert report["verdict"] == "PASS"
    assert _check(report, "policy_file")["status"] == "ok"
    settings = report["settings"]
    assert isinstance(settings, dict)
    assert settings["default_timeout_seconds"] == 12


def test_malformed_policy_file_is_a_named_refusal_not_a_traceback(monkeypatch, tmp_path) -> None:
    _clean_env(monkeypatch)
    path, report, info = _policy_report(monkeypatch, tmp_path, "schema_version = [\n")
    assert info["status"] == "refused"
    assert info["reason"] == "policy_file_parse_error"
    assert info["path"] == str(path)
    assert "Traceback" not in dump_json(report)
    assert report["verdict"] == "FAIL"
    assert report["settings"] is None
    assert _check(report, "policy_file")["status"] == "fail"
    assert _check(report, "host_policy")["status"] == "unresolved"


def test_missing_policy_file_is_the_missing_refusal(monkeypatch, tmp_path) -> None:
    """The missing-file refusal carries one reason prefix in detail and the check row.
    Killer mutant: prepend the reason twice in the audit check row mutant M31.
    """
    _clean_env(monkeypatch)
    path = tmp_path / "gone.toml"
    monkeypatch.setenv("CRAWLUTRON_POLICY_FILE", str(path))
    report = audit_report()
    info = report["policy_file"]
    assert isinstance(info, dict)
    expected = (
        f"policy_file_missing: {path}: policy file not found; point CRAWLUTRON_POLICY_FILE "
        "at an existing policy.toml or unset it"
    )
    assert info["status"] == "refused" and info["reason"] == "policy_file_missing"
    assert info["detail"] == expected
    assert _check(report, "policy_file")["detail"] == expected
    assert report["verdict"] == "FAIL"


def test_schema_refusal_detail_appears_once_in_the_check_row(monkeypatch, tmp_path) -> None:
    """A schema refusal detail carries its reason prefix once in the policy_file check row.
    Killer mutant: prepend the reason twice in the audit check row mutant M31.
    """
    _clean_env(monkeypatch)
    path, report, info = _policy_report(monkeypatch, tmp_path, 'schema_version = "1999-01-01"\n')
    expected = (
        f"policy_file_schema_refusal: {path}: stale schema_version: this build accepts "
        "'2026-06-23'; set schema_version = \"2026-06-23\""
    )
    assert info["status"] == "refused" and info["reason"] == "policy_file_schema_refusal"
    assert info["detail"] == expected
    assert _check(report, "policy_file")["detail"] == expected


def test_invalid_utf8_policy_path_env_is_a_named_path_refusal(monkeypatch) -> None:
    """A surrogate env path becomes the typed path refusal, never a traceback.
    Killer mutant: catch only PolicyFileRefusal in the audit resolve guard mutant M16g.
    """
    _clean_env(monkeypatch)
    monkeypatch.setenv("CRAWLUTRON_POLICY_FILE", "\udcff/policy\udcff.toml")
    report = audit_report()
    info = report["policy_file"]
    assert isinstance(info, dict)
    expected = (
        "policy_file_path_refusal: expected valid UTF-8 path text "
        "(for example --policy policy.toml); omit it for no assertion"
    )
    assert info["detail"] == expected
    assert _check(report, "policy_file")["detail"] == expected
    assert info["path"] is None and info["reason"] == "policy_file_path_refusal"
    assert report["verdict"] == "FAIL" and "Traceback" not in dump_json(report)


def test_invalid_environment_settings_are_a_named_refusal(monkeypatch) -> None:
    _clean_env(monkeypatch)
    monkeypatch.setenv("CRAWLUTRON_EGRESS_PROXY_URL", "ftp://example.com")
    report = audit_report()
    assert report["settings"] is None
    assert report["verdict"] == "FAIL"
    row = _check(report, "settings_resolution")
    assert row["status"] == "fail"
    assert "settings_invalid" in str(row["detail"])


def test_private_target_guard_enabled_fails_and_names_the_knob(monkeypatch) -> None:
    _clean_env(monkeypatch)
    monkeypatch.setenv("CRAWLUTRON_ALLOW_PRIVATE_TARGETS", "1")
    report = audit_report()
    assert report["allow_private_targets"] is True
    assert report["verdict"] == "FAIL"
    row = _check(report, "ssrf_private_targets")
    assert row["status"] == "fail"
    assert "CRAWLUTRON_ALLOW_PRIVATE_TARGETS" in str(row["detail"])


def test_secret_env_values_are_never_emitted(monkeypatch) -> None:
    _clean_env(monkeypatch)
    tavily = "sk-live-planted-secret"
    webhook = "whsec-planted-secret"
    monkeypatch.setenv("CRAWLUTRON_TAVILY_API_KEY", tavily)
    monkeypatch.setenv("CRAWLUTRON_WEBHOOK_SECRET", webhook)
    monkeypatch.setenv("CRAWLUTRON_WARMUP_URLS", "http://alice:s3cret@example.com/a")
    report = audit_report()
    rendered = dump_json(report)
    assert tavily not in rendered
    assert webhook not in rendered
    assert "s3cret" not in rendered
    assert "[REDACTED]" in rendered
    settings = report["settings"]
    assert isinstance(settings, dict)
    assert settings["tavily_api_key"] == "[REDACTED]"
    assert settings["warmup_urls"] == ["[REDACTED]"]


def test_host_policy_and_robots_checks_report_resolved_values(monkeypatch) -> None:
    _clean_env(monkeypatch)
    monkeypatch.setenv("CRAWLUTRON_ALLOWED_HOSTS", "Example.com,*.sub.example.org")
    monkeypatch.setenv("CRAWLUTRON_DENIED_HOSTS", "ads.example.com")
    monkeypatch.setenv("CRAWLUTRON_RESPECT_ROBOTS", "false")
    report = audit_report()
    row = _check(report, "host_policy")
    assert row["status"] == "ok"
    assert row["detail"] == "2 allowed, 1 denied"
    assert _check(report, "robots_policy")["detail"] == "respect_robots=False"


def test_decompression_cap_reports_the_derived_guard_not_a_stale_number(monkeypatch) -> None:
    _clean_env(monkeypatch)
    row = _check(audit_report(), "decompression_cap")
    detail = str(row["detail"])
    assert "max_output_bytes" in detail
    assert "required keyword" in detail
    assert str(DEFAULT_MAX_CONTENT_LENGTH_BYTES) in detail
    assert str(MAX_CONTENT_LENGTH_BYTES) in detail
    assert "25 MiB" not in detail


def test_decompression_cap_fails_when_the_live_signature_loses_the_required_keyword(monkeypatch) -> None:
    _clean_env(monkeypatch)

    def loose(body, content_encoding):
        return b""

    monkeypatch.setattr("crawlutron.deployment_audit.decompress_body", loose)
    row = _check(audit_report(), "decompression_cap")
    assert row["status"] == "fail"


def test_secret_redaction_fails_when_the_live_projection_stops_masking(monkeypatch) -> None:
    _clean_env(monkeypatch)
    monkeypatch.setattr(
        "crawlutron.deployment_audit.redacted_projection",
        lambda obj: {name: "" for name in vars(obj) if not name.startswith("_")},
    )
    row = _check(audit_report(), "secret_redaction")
    assert row["status"] == "fail"
    assert "tavily_api_key" in str(row["detail"])


def _report_and_derived(monkeypatch) -> tuple[dict[str, object], set[str]]:
    _clean_env(monkeypatch)
    report = audit_report()
    return report, set(RECOGNIZED_ENV_NAMES) | set(process_hatches().values())


def _resolve_node(citation: str) -> object:
    path, *parts = citation.split("::")
    module_name = path.removesuffix(".py").replace("/", ".")
    node: object = importlib.import_module(module_name)
    for part in parts:
        node = getattr(node, part)
    return node


def test_every_check_citation_resolves_to_a_collectible_test_function(monkeypatch) -> None:
    _clean_env(monkeypatch)
    report = audit_report()
    rows = report["checks"]
    assert isinstance(rows, list)
    assert rows
    for row in rows:
        citation = str(row["invariant"])
        path, *parts = citation.split("::")
        assert path.startswith("tests/") and path.endswith(".py"), citation
        assert parts and parts[-1].startswith("test_"), citation
        assert callable(_resolve_node(citation)), citation


def test_the_resolved_node_check_refuses_a_missing_class_qualifier() -> None:
    with pytest.raises(AttributeError):
        _resolve_node("tests/transport/test_ssrf.py::test_admission_blocks_private_targets")


def test_derived_roster_equality_gives_every_knob_a_check_row(monkeypatch) -> None:
    report, derived = _report_and_derived(monkeypatch)
    covered = [knob for row in _checks(report) for knob in _row_knobs(row)]
    assert set(covered) == derived, f"uncovered={sorted(derived - set(covered))}"
    assert sorted(covered) == sorted(set(covered))


def test_the_closure_equality_names_a_missing_knob_row(monkeypatch) -> None:
    report, derived = _report_and_derived(monkeypatch)
    rows = [row for row in _checks(report) if _row_knobs(row) != ["CRAWLUTRON_DEFAULT_TIMEOUT_SECONDS"]]
    covered = {knob for row in rows for knob in _row_knobs(row)}
    assert derived - covered == {"CRAWLUTRON_DEFAULT_TIMEOUT_SECONDS"}


@pytest.mark.parametrize("knob", MALFORMED_PORT_KNOBS)
def test_malformed_port_env_is_a_host_policy_fail_not_a_traceback(monkeypatch, knob) -> None:
    _clean_env(monkeypatch)
    secret = "notaport-SECRET-bbb"
    monkeypatch.setenv(knob, secret)
    report = audit_report()
    assert report["verdict"] == "FAIL"
    host_row = _check(report, "host_policy")
    assert host_row["status"] == "fail"
    assert "invalid_port_config" in str(host_row["detail"])
    settings_row = _check(report, "settings_resolution")
    assert settings_row["status"] == "fail"
    assert "invalid_port_config" in str(settings_row["detail"])
    rendered = dump_json(report)
    assert secret not in rendered


def test_stale_policy_schema_secret_is_not_echoed(monkeypatch, tmp_path) -> None:
    _clean_env(monkeypatch)
    secret = "sk-policy-SECRET-lll"
    _path, report, info = _policy_report(monkeypatch, tmp_path, f'schema_version = "{secret}"\n')
    assert info["status"] == "refused"
    assert info["reason"] == "policy_file_schema_refusal"
    assert secret not in dump_json(report)
    assert secret not in str(info["detail"])


@pytest.mark.parametrize(("knob", "secret"), INVALID_SECRET_CASES)
def test_invalid_knob_secret_never_reaches_logs_or_report(monkeypatch, caplog, knob, secret) -> None:
    _clean_env(monkeypatch)
    monkeypatch.setenv(knob, secret)
    with caplog.at_level(logging.WARNING):
        report = audit_report()
    assert secret not in dump_json(report)
    assert all(secret not in str(record.__dict__) for record in caplog.records)
