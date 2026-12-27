"""One diagnostic door: hostile raw, normalized and query-secret matrix across every sink."""

from __future__ import annotations

import io
import logging
from contextlib import redirect_stderr

import pytest

from crawlutron.config.policy_file import PolicyFileRefusal, load_policy_file
from crawlutron.console import console_parser, redacted_text
from crawlutron.runtime.logging_config import failure_extra
from tests._log_sink import records, service_json_sink, sink_text

RAW = "https://user:secret@example.com/policy.toml"
NORMALIZED = "https:/user:secret@example.com/policy.toml"
QUERY = "https://example.com/policy.toml?token=secret"
ORDINARY = "/opt/ordinary/policy.toml"


@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        (RAW, "[REDACTED]"),
        (NORMALIZED, "[REDACTED]"),
        (QUERY, "[REDACTED]"),
        (ORDINARY, ORDINARY),
    ],
    ids=["raw-userinfo", "normalized-userinfo", "query-secret", "ordinary"],
)
def test_redacted_text_masks_whole_tokens_and_keeps_ordinary_paths(raw: str, expected: str) -> None:
    """The shared door redacts credential-bearing whole tokens and preserves ordinary paths.
    Killer mutant: a sink bypasses redacted_text mutant M2.
    """
    assert redacted_text(raw) == expected
    assert "secret" not in redacted_text(raw) or raw == ORDINARY


def test_a_suffix_refusal_renders_raw_userinfo_redacted() -> None:
    """A YAML suffix refusal with URL-shaped path redacts both str and args.
    Killer mutant: render detail f-string without redacted_text mutant M1.
    """
    with pytest.raises(PolicyFileRefusal) as caught:
        load_policy_file("https://user:secret@example.com/policy.yml")
    expected = (
        "policy_file_schema_refusal: [REDACTED] policy files are TOML, not .yml; "
        "rename policy.yml to policy.toml"
    )
    assert str(caught.value) == expected
    assert caught.value.args == (expected,)
    assert "secret" not in str(caught.value)


def test_the_service_stderr_refusal_is_redacted_with_the_exact_line(monkeypatch, capsys) -> None:
    """The service startup refusal renders its structured refusal redacted, exact line.
    Killer mutant: service writes structured refusal.path directly mutant M6b.
    """
    from crawlutron_service import __main__ as service_main

    for name in ("CRAWLUTRON_WORKERS", "CRAWLUTRON_HOST", "CRAWLUTRON_LOG_LEVEL", "CRAWLUTRON_POLICY_FILE"):
        monkeypatch.delenv(name, raising=False)
    called: list[object] = []
    monkeypatch.setattr(service_main.uvicorn, "run", lambda *args, **kwargs: called.append((args, kwargs)))
    assert service_main.main(["--policy", RAW]) == 2
    assert called == []
    err = capsys.readouterr().err
    assert err == (
        "crawlutron-service: policy_file_missing: [REDACTED] policy file not found; "
        "point CRAWLUTRON_POLICY_FILE at an existing policy.toml or unset it\n"
    )
    assert "secret" not in err and "Traceback" not in err


def test_the_service_value_error_line_is_redacted_with_exact_line(monkeypatch, capsys) -> None:
    """A raw service ValueError line passes redacted_text before stderr.
    Killer mutant: service writes the raw ValueError text mutant M6.
    """
    from crawlutron_service import __main__ as service_main

    def _refuse(*args, **kwargs):
        raise ValueError(f"bad {RAW} and {QUERY}")

    monkeypatch.setattr(service_main, "resolve_workers", _refuse)
    monkeypatch.setattr(service_main.uvicorn, "run", lambda *a, **k: None)
    assert service_main.main([]) == 2
    err = capsys.readouterr().err
    assert err == "crawlutron-service: bad [REDACTED] and [REDACTED]\n"
    assert "secret" not in err


def test_the_json_log_sink_redacts_message_extras_exception_and_traceback(tmp_path) -> None:
    """Every JSON log field (message, extra, exception, traceback) uses redacted_text.
    Killer mutant: a sink line reverts to raw formatting mutant M2.
    """
    log_file = tmp_path / "redaction.jsonl"
    error = ValueError(f"failed at {RAW} and {QUERY}")
    with service_json_sink(log_file):
        logging.getLogger("probe").warning(
            "saw %s and %s",
            RAW,
            QUERY,
            extra={
                "url": RAW,
                "policy_file": NORMALIZED,
                "query": QUERY,
                "nested": {"detail": RAW},
            },
        )
        logging.getLogger("probe").error("exploded", exc_info=error)
        logging.getLogger("probe").error("traceback %s", RAW, extra=failure_extra(error, url=QUERY))
    recs = records(log_file)
    assert len(recs) == 3
    message = recs[0]
    assert message["message"] == "saw [REDACTED] and [REDACTED]"
    assert message["url"] == "[REDACTED]"
    assert message["policy_file"] == "[REDACTED]"
    assert message["query"] == "[REDACTED]"
    nested = message["nested"]
    assert isinstance(nested, dict)
    assert nested["detail"] == "[REDACTED]"
    exception = recs[1]["exception"]
    assert isinstance(exception, str)
    assert "failed at [REDACTED] and [REDACTED]" in exception
    assert "secret" not in exception
    traceback_line = recs[2]["traceback"]
    assert isinstance(traceback_line, str)
    assert "[REDACTED]" in traceback_line
    assert "secret" not in traceback_line
    assert recs[2]["url"] == "[REDACTED]"
    assert "secret" not in sink_text(log_file)


def test_the_parser_error_line_uses_redacted_text_with_the_exact_final_line() -> None:
    """SafeArgumentParser.error renders through redacted_text, not masked-only text.
    Killer mutant: revert parser to an unredacted message mutant M7.
    """
    parser = console_parser("probe", ())
    stderr = io.StringIO()
    with redirect_stderr(stderr), pytest.raises(SystemExit):
        parser.error(f"bad value {RAW} and {QUERY}")
    lines = stderr.getvalue().splitlines()
    assert lines[-1] == "probe: error: bad value [REDACTED] and [REDACTED]"
    assert "secret" not in stderr.getvalue()


def test_the_audit_report_redacts_refusal_path_detail_and_loaded_path(monkeypatch, tmp_path) -> None:
    """Audit renders refusal path/detail and loaded path through redacted_text.
    Killer mutants: raw path at _policy_info loaded row or unredacted detail mutant M4.
    """
    from crawlutron.deployment_audit import audit_report

    monkeypatch.setenv("CRAWLUTRON_POLICY_FILE", RAW)
    report = audit_report()
    policy = report["policy_file"]
    assert isinstance(policy, dict)
    assert policy["status"] == "refused"
    assert policy["path"] == "[REDACTED]"
    assert "secret" not in str(policy["detail"])
    checks = report["checks"]
    assert isinstance(checks, list)
    refused_row = next(row for row in checks if isinstance(row, dict) and row["name"] == "policy_file")
    assert "secret" not in str(refused_row["detail"])

    secret_dir = tmp_path / "user:secret@example.com"
    secret_dir.mkdir()
    valid = secret_dir / "policy.toml"
    valid.write_text('schema_version = "2026-06-23"\n', encoding="utf-8")
    monkeypatch.setenv("CRAWLUTRON_POLICY_FILE", str(valid))
    loaded_report = audit_report()
    loaded = loaded_report["policy_file"]
    assert isinstance(loaded, dict)
    assert loaded["status"] == "loaded"
    assert loaded["path"] == "[REDACTED]"
    assert "secret" not in str(loaded_report["policy_file"])


def test_audit_loaded_path_row_uses_the_full_diagnostic_composition(monkeypatch, tmp_path) -> None:
    """A loaded path carrying userinfo is rendered redacted, not raw.
    Killer mutant: raw str(loaded.path) in the loaded audit row mutant M4.
    """
    from crawlutron.deployment_audit import audit_report

    secret_dir = tmp_path / "user:secret@example.com"
    secret_dir.mkdir()
    (secret_dir / "policy.toml").write_text('schema_version = "2026-06-23"\n', encoding="utf-8")
    monkeypatch.setenv("CRAWLUTRON_POLICY_FILE", str(secret_dir / "policy.toml"))
    report = audit_report()
    loaded = report["policy_file"]
    assert isinstance(loaded, dict)
    assert loaded["path"] == "[REDACTED]"
    assert "secret" not in str(loaded["path"])
