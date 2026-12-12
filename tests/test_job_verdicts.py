"""The gate verdict: a job's conclusion is checked against the junit it uploaded."""

from __future__ import annotations

import runpy
import sys
from pathlib import Path

import pytest

from scripts.job_verdicts import (
    CANCELLED_AFTER_FAILURE,
    CANCELLED_AFTER_SUCCESS,
    FAILED,
    NEVER_RAN,
    PASSED,
    classify,
    evidence_directories,
    evidence_for,
    main,
    message,
    read_evidence,
    verdicts,
)
from tests.chokepoint_paths import REPO_ROOT


def _totals(tests: int = 0, failures: int = 0, errors: int = 0, skipped: int = 0) -> dict[str, int]:
    """The evidence record a junit directory should produce."""
    return {"tests": tests, "failures": failures, "errors": errors, "skipped": skipped}


def _junit(directory: Path, name: str, *cases: str) -> Path:
    """One junit file; each case is a testcase's inner XML (empty means passed)."""
    directory.mkdir(parents=True, exist_ok=True)
    body = "".join(
        f'<testcase classname="tests.a" name="test_{index}">{case}</testcase>'
        for index, case in enumerate(cases)
    )
    path = directory / name
    path.write_text(f"<testsuite>{body}</testsuite>", encoding="utf-8")
    return path


def test_a_success_is_green_and_quiet() -> None:
    verdict = classify("success", None)
    assert verdict == PASSED
    assert message("ruff", "success", verdict, None) is None


def test_a_failure_names_that_it_ran_and_failed() -> None:
    verdict = classify("failure", None)
    assert verdict == FAILED
    line = message("battery", "failure", verdict, None)
    assert line is not None
    assert "ran and failed" in line


def test_a_conclusion_outside_the_vocabulary_is_never_green() -> None:
    """An unknown conclusion verb must red, never read as merely unsettled.

    ``timed_out`` and ``startup_failure`` are real GitHub values; a classifier
    mapping them to a non-red verdict reports a dead job as noise.
    """
    for conclusion in ("startup_failure", "timed_out", "stale", "CANCELLED"):
        verdict = classify(conclusion, None)
        assert verdict == FAILED, f"{conclusion} must red the gate, not read as unsettled"


def test_a_cancelled_job_with_no_artifact_is_never_ran(tmp_path: Path) -> None:
    assert read_evidence(tmp_path / "absent") is None
    verdict = classify("cancelled", None)
    assert verdict == NEVER_RAN
    line = message("battery", "cancelled", verdict, None)
    assert line is not None
    assert "killed or never executed" in line
    assert "no junit evidence" in line


def test_a_skipped_job_is_never_ran_even_beside_an_artifact() -> None:
    """A skipped job cannot have uploaded anything; an artifact beside it is not its own."""
    assert classify("skipped", _totals(tests=1)) == NEVER_RAN


def test_a_cancelled_job_with_a_green_artifact_is_named_not_silently_equal(tmp_path: Path) -> None:
    _junit(tmp_path, "junit-real-pbkdf2.xml", "")
    evidence = read_evidence(tmp_path)
    assert evidence == _totals(tests=1)

    verdict = classify("cancelled", evidence)

    assert verdict == CANCELLED_AFTER_SUCCESS
    line = message("real-pbkdf2", "cancelled", verdict, evidence)
    assert line is not None
    assert "1 passed" in line
    assert "incident mislabel" in line
    assert "never treat cancelled as evidence about the diff" in line


def test_a_cancelled_job_with_a_failing_artifact_is_named_failed(tmp_path: Path) -> None:
    _junit(tmp_path, "junit-1.xml", "", "<failure>boom</failure>")
    evidence = read_evidence(tmp_path)
    assert evidence is not None

    verdict = classify("cancelled", evidence)

    assert verdict == CANCELLED_AFTER_FAILURE
    line = message("battery", "cancelled", verdict, evidence)
    assert line is not None
    assert "ran and failed" in line
    assert "1 failed" in line


def test_an_error_child_counts_as_a_failure(tmp_path: Path) -> None:
    _junit(tmp_path, "junit-1.xml", "<error>kaput</error>")
    evidence = read_evidence(tmp_path)
    assert evidence is not None
    assert classify("cancelled", evidence) == CANCELLED_AFTER_FAILURE


def test_an_all_skipped_artifact_proves_no_work(tmp_path: Path) -> None:
    _junit(tmp_path, "junit-1.xml", "<skipped/>")
    evidence = read_evidence(tmp_path)
    assert evidence == _totals(tests=1, skipped=1)
    verdict = classify("cancelled", evidence)
    assert verdict == NEVER_RAN
    line = message("battery", "cancelled", verdict, evidence)
    assert line is not None
    assert "1 skipped" in line, "the line must say what the artifact actually recorded"
    assert "no junit evidence" not in line, "an all-skipped artifact is evidence, not a missing one"


def test_an_empty_artifact_proves_no_work(tmp_path: Path) -> None:
    _junit(tmp_path, "junit-1.xml")
    evidence = read_evidence(tmp_path)
    assert evidence == _totals()
    assert classify("cancelled", evidence) == NEVER_RAN


def test_the_verdict_merges_every_shard_artifact(tmp_path: Path) -> None:
    """One green shard beside a red one is a failure, not a pass by first file."""
    root = tmp_path / "junit-evidence"
    _junit(root / "junit-results-1", "junit-1.xml", "")
    _junit(root / "junit-results-2", "junit-2.xml", "<failure>boom</failure>")
    jobs = [("battery", "cancelled")]

    [(name, conclusion, verdict, evidence)] = verdicts(jobs, evidence_for(jobs, root, []))

    assert (name, conclusion) == ("battery", "cancelled")
    assert verdict == CANCELLED_AFTER_FAILURE
    assert evidence is not None and evidence["tests"] == 2


def test_a_named_directory_is_evidence_for_its_job(tmp_path: Path) -> None:
    """The coverage job keeps the artifacts under its own layout, not artifact names."""
    _junit(tmp_path / "junit" / "real-pbkdf2", "junit-real-pbkdf2.xml", "")
    jobs = [("real-pbkdf2", "cancelled")]

    [(_, _, verdict, evidence)] = verdicts(
        jobs, evidence_for(jobs, tmp_path / "absent", [("real-pbkdf2", tmp_path / "junit" / "real-pbkdf2")])
    )

    assert verdict == CANCELLED_AFTER_SUCCESS
    assert evidence == _totals(tests=1)


def test_a_missing_evidence_root_is_no_evidence(tmp_path: Path) -> None:
    assert evidence_directories(tmp_path / "absent", "battery") == []


def test_the_artifact_names_map_to_their_jobs(tmp_path: Path) -> None:
    """The mapping is by declared prefix: a foreign artifact is not this job's evidence."""
    root = tmp_path / "junit-evidence"
    for name in ("junit-results-1", "junit-results-2", "junit-real-pbkdf2", "coverage-report"):
        _junit(root / name, "junit.xml")

    assert [path.name for path in evidence_directories(root, "battery")] == [
        "junit-results-1",
        "junit-results-2",
    ]
    assert [path.name for path in evidence_directories(root, "real-pbkdf2")] == ["junit-real-pbkdf2"]
    assert evidence_directories(root, "test-browser") == []


def test_a_directory_without_xml_is_not_evidence(tmp_path: Path) -> None:
    """An empty artifact directory proves nothing: only uploaded reports count."""
    root = tmp_path / "junit-evidence"
    (root / "junit-results-1").mkdir(parents=True)
    _junit(root / "junit-results-2", "junit-2.xml")

    assert [path.name for path in evidence_directories(root, "battery")] == ["junit-results-2"]


def test_an_unreadable_artifact_refuses_by_name(tmp_path: Path) -> None:
    """A corrupt artifact is not a pass: the gate says so and stays red."""
    _junit(tmp_path / "junit-results-1", "junit-1.xml")
    (tmp_path / "junit-results-1" / "junit-1.xml").write_text("<testsuite>", encoding="utf-8")

    assert main(["--job", "battery=cancelled", "--evidence-root", str(tmp_path)]) == 1


def test_record_mode_records_unreadable_evidence_instead_of_reddening(tmp_path: Path, capsys) -> None:
    _junit(tmp_path / "junit-results-1", "junit-1.xml")
    (tmp_path / "junit-results-1" / "junit-1.xml").write_text("<testsuite>", encoding="utf-8")

    assert main(["--record", "--job", "battery=cancelled", "--evidence-root", str(tmp_path)]) == 0

    assert "unreadable junit evidence" in capsys.readouterr().out


def test_the_cli_reds_when_any_job_is_red(tmp_path: Path) -> None:
    _junit(tmp_path, "junit-real-pbkdf2.xml", "")
    code = main(
        [
            "--job",
            "ruff=success",
            "--job",
            "real-pbkdf2=cancelled",
            "--evidence-root",
            str(tmp_path),
        ]
    )
    assert code == 1


def test_the_cli_is_green_only_when_every_job_passed() -> None:
    assert main(["--job", "ruff=success", "--job", "mypy=success"]) == 0


def test_record_mode_names_a_red_without_failing_the_step(tmp_path: Path, capsys) -> None:
    """The recording step cannot be the gate: the aggregate owns the red."""
    _junit(tmp_path / "junit-real-pbkdf2", "junit-real-pbkdf2.xml", "")

    assert main(["--record", "--job", "real-pbkdf2=cancelled", "--evidence-root", str(tmp_path)]) == 0

    out = capsys.readouterr().out
    assert out.startswith("verdicts=")
    assert "incident mislabel" in out


def test_record_mode_is_empty_when_everything_passed(capsys) -> None:
    assert main(["--record", "--job", "ruff=success"]) == 0
    assert capsys.readouterr().out == "verdicts=\n"


@pytest.mark.parametrize(
    "value", ["ruff", "=success", "ruff="], ids=["no-separator", "no-name", "no-conclusion"]
)
def test_a_malformed_job_argument_is_refused(value: str) -> None:
    with pytest.raises(SystemExit) as refusal:
        main(["--job", value])
    assert refusal.value.code == 2


@pytest.mark.parametrize(
    "value", ["battery", "=junit", "battery="], ids=["no-separator", "no-name", "no-directory"]
)
def test_a_malformed_evidence_argument_is_refused(value: str) -> None:
    with pytest.raises(SystemExit) as refusal:
        main(["--job", "battery=cancelled", "--evidence", value])
    assert refusal.value.code == 2


def test_an_evidence_argument_names_a_job_and_a_directory(tmp_path: Path) -> None:
    _junit(tmp_path / "held", "junit-1.xml", "")

    code = main(
        [
            "--job",
            "battery=cancelled",
            "--evidence-root",
            str(tmp_path / "absent"),
            "--evidence",
            f"battery={tmp_path / 'held'}",
        ]
    )

    assert code == 1, "a cancelled job is red even when its evidence says it passed"


def test_the_script_guard_exits_with_the_verdict(monkeypatch) -> None:
    """A green-only job exits 0 through the ``__main__`` guard, never the step itself."""
    script = REPO_ROOT / "scripts" / "job_verdicts.py"
    monkeypatch.setattr(sys, "argv", ["job_verdicts", "--job", "ruff=success"])

    with pytest.raises(SystemExit) as exit_code:
        runpy.run_path(str(script), run_name="__main__")

    assert exit_code.value.code == 0
