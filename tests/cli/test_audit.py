"""`crawlutron audit --json`: deployment compliance report from resolved configuration."""

from __future__ import annotations

import io
import json
import logging
import sys

import pytest

from crawlutron_cli.__main__ import EXIT_SUCCESS, EXIT_USAGE, main
from tests._audit_cases import INVALID_SECRET_CASES, MALFORMED_PORT_KNOBS, clean_audit_env
from tests._policy_file_cases import use_policy


def _clean_env(monkeypatch) -> None:
    clean_audit_env(monkeypatch)


def test_audit_json_emits_the_report_and_exits_zero(monkeypatch, capsys) -> None:
    _clean_env(monkeypatch)
    assert main(["audit", "--json"]) == EXIT_SUCCESS
    captured = capsys.readouterr()
    report = json.loads(captured.out)
    assert report["report"] == "crawlutron-audit-v1"
    assert report["operator_roster"]["count"] == 52
    assert report["operator_roster"]["hatches"]
    assert report["policy_file"]["status"] == "unset"
    assert report["allow_private_targets"] is False
    assert report["verdict"] == "PASS"
    assert report["checks"]
    assert all(row["invariant"].startswith("tests/") for row in report["checks"])
    assert "Traceback" not in captured.err


def test_audit_json_redacts_planted_secret_env_value(monkeypatch, capsys) -> None:
    _clean_env(monkeypatch)
    secret = "sk-live-cli-planted-secret"
    monkeypatch.setenv("CRAWLUTRON_TAVILY_API_KEY", secret)
    assert main(["audit", "--json"]) == EXIT_SUCCESS
    out = capsys.readouterr().out
    assert secret not in out
    assert "[REDACTED]" in out
    report = json.loads(out)
    assert report["settings"]["tavily_api_key"] == "[REDACTED]"


def test_audit_private_target_guard_enabled_exits_non_zero_naming_knob(monkeypatch, capsys) -> None:
    _clean_env(monkeypatch)
    monkeypatch.setenv("CRAWLUTRON_ALLOW_PRIVATE_TARGETS", "1")
    code = main(["audit", "--json"])
    out = capsys.readouterr().out
    assert code == 6
    report = json.loads(out)
    assert report["allow_private_targets"] is True
    assert report["verdict"] == "FAIL"
    assert "CRAWLUTRON_ALLOW_PRIVATE_TARGETS" in out


def test_audit_malformed_policy_file_emits_a_structured_refusal(monkeypatch, capsys, tmp_path) -> None:
    _clean_env(monkeypatch)
    use_policy(monkeypatch, tmp_path, "schema_version = [\n")
    code = main(["audit", "--json"])
    out = capsys.readouterr().out
    report = json.loads(out)
    assert report["policy_file"]["status"] == "refused"
    assert report["policy_file"]["reason"] == "policy_file_parse_error"
    assert report["verdict"] == "FAIL"
    assert code == 6
    assert "Traceback" not in out


@pytest.mark.parametrize(
    "raw", ["\udcff", "\udcff/policy\udcff.toml", "  \udcff  "], ids=["bare", "path", "padded"]
)
def test_audit_invalid_utf8_policy_path_exits_six_as_json_refusal(monkeypatch, capsys, raw: str) -> None:
    """Invalid UTF-8 policy path reports a structured failure and exit 6, never 70.
    Killer mutant: let PolicyPathRefusal escape audit main mutant M16g.
    """
    _clean_env(monkeypatch)
    monkeypatch.setenv("CRAWLUTRON_POLICY_FILE", raw)
    status = main(["audit", "--json"])
    captured = capsys.readouterr()
    assert status == 6 and not captured.err
    body = json.loads(captured.out)
    assert body["policy_file"]["reason"] == "policy_file_path_refusal"
    assert body["policy_file"]["status"] == "refused"
    assert body["verdict"] == "FAIL"
    assert "Traceback" not in captured.out


@pytest.mark.parametrize("argv", [["audit"], ["audit", "--json", "extra"], ["audit", "--pretty"]])
def test_audit_requires_json_only(monkeypatch, capsys, argv) -> None:
    _clean_env(monkeypatch)
    assert main(argv) == EXIT_USAGE
    captured = capsys.readouterr()
    assert "usage: crawlutron" in captured.err
    assert captured.out == ""


def test_unknown_token_still_usage_errors_naming_audit(monkeypatch, capsys) -> None:
    _clean_env(monkeypatch)
    assert main(["zzz"]) == EXIT_USAGE
    stderr = capsys.readouterr().err
    assert "valid commands: crawl, admit, up, service, mcp, audit" in stderr


def test_audit_with_text_only_stdout_reports_one_line_and_exits_five(monkeypatch, capsys) -> None:
    _clean_env(monkeypatch)
    monkeypatch.setattr(sys, "stdout", io.StringIO())
    assert main(["audit", "--json"]) == 5
    stderr = capsys.readouterr().err
    assert "cannot write service bytes" in stderr


@pytest.mark.parametrize("knob", MALFORMED_PORT_KNOBS)
def test_audit_malformed_port_env_is_structured_fail_exit_six(monkeypatch, capsys, knob) -> None:
    _clean_env(monkeypatch)
    secret = "notaport-SECRET-bbb"
    monkeypatch.setenv(knob, secret)
    code = main(["audit", "--json"])
    captured = capsys.readouterr()
    assert code == 6
    assert "Traceback" not in captured.err
    assert "Traceback" not in captured.out
    assert secret not in captured.err
    assert secret not in captured.out
    report = json.loads(captured.out)
    host_row = next(row for row in report["checks"] if row["name"] == "host_policy")
    assert host_row["status"] == "fail"
    assert "invalid_port_config" in host_row["detail"]


def test_audit_unexpected_failure_is_one_line_and_exit_seventy(monkeypatch, capsys) -> None:
    _clean_env(monkeypatch)

    def explode() -> dict[str, object]:
        raise RuntimeError("boom http://alice:pw@example.com/x")

    monkeypatch.setattr("crawlutron_cli.__main__.audit_report", explode)
    code = main(["audit", "--json"])
    captured = capsys.readouterr()
    assert code == 70
    assert captured.out == ""
    assert "crawlutron: internal error: RuntimeError" in captured.err
    assert "Traceback" not in captured.err
    assert "alice:pw" not in captured.err


def test_audit_invalid_knob_secrets_keep_stderr_clean(monkeypatch, capsys, caplog) -> None:
    for knob, secret in INVALID_SECRET_CASES:
        with monkeypatch.context() as patch:
            clean_audit_env(patch)
            patch.setenv(knob, secret)
            with caplog.at_level(logging.WARNING):
                code = main(["audit", "--json"])
            captured = capsys.readouterr()
            assert code == 0
            assert secret not in captured.err
            assert secret not in captured.out
            assert all(secret not in str(record.__dict__) for record in caplog.records)
        caplog.clear()


def test_audit_stale_policy_schema_secret_is_not_echoed(monkeypatch, capsys, tmp_path) -> None:
    _clean_env(monkeypatch)
    secret = "sk-policy-SECRET-lll"
    use_policy(monkeypatch, tmp_path, f'schema_version = "{secret}"\n')
    code = main(["audit", "--json"])
    captured = capsys.readouterr()
    assert code == 6
    assert secret not in captured.out
    assert secret not in captured.err
