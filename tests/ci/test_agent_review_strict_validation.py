"""Strict, fail-closed validation for review verdicts and probe artifacts."""

from __future__ import annotations

import hashlib
import json
from pathlib import Path
from typing import TYPE_CHECKING

import httpx
import pytest

if TYPE_CHECKING:
    from tests._support._review_contract import Verdict

_SEVERITY_BY_INDEX = ("P0", "P1", "P2", "P3")
_CONFIDENCE_BY_INDEX = ("High", "Medium", "Low")


def _finding(**overrides: object) -> dict[str, object]:
    finding: dict[str, object] = {
        "file": "x.py",
        "line": 1,
        "severity": "P1",
        "rule": "r",
        "rationale": "x",
        "confidence": "High",
    }
    finding.update(overrides)
    return finding


def _verdict_payload(**overrides: object) -> dict[str, object]:
    payload: dict[str, object] = {"verdict": "APPROVE", "findings": [], "summary": "ok"}
    payload.update(overrides)
    return payload


def _probe_result(**overrides: object) -> dict[str, object]:
    result: dict[str, object] = {
        "name": "invariants",
        "argv": ["probe"],
        "exit_code": 0,
        "duration_ms": 1,
        "stdout_path": "probe.stdout.txt",
        "stderr_path": "probe.stderr.txt",
        "stdout_sha256": hashlib.sha256(b"stdout").hexdigest(),
        "stderr_sha256": hashlib.sha256(b"stderr").hexdigest(),
    }
    result.update(overrides)
    return result


def _artifact(name: str, data: object) -> dict[str, object]:
    return {"name": name, "result": _probe_result(name=name), "data": data}


def _validate(payload: dict[str, object]) -> Verdict:
    from scripts.agent_review import validate_verdict

    return validate_verdict(json.dumps(payload))


def test_a_verdict_finding_at_line_zero_is_refused() -> None:
    """Line 0 can never name a source line, so the verdict must be refused."""
    with pytest.raises(ValueError, match="greater than or equal to 1"):
        _validate(_verdict_payload(findings=[_finding(line=0)]))


@pytest.mark.parametrize("line", [-5, 0])
def test_a_non_positive_finding_line_is_refused(line: int) -> None:
    """Negative and zero lines are both refused."""
    with pytest.raises(ValueError):
        _validate(_verdict_payload(findings=[_finding(line=line)]))


@pytest.mark.parametrize("line", [True, 1.5, "1", None])
def test_a_non_integer_finding_line_is_refused(line: object) -> None:
    """A boolean, float, or string is not a source line."""
    with pytest.raises(ValueError):
        _validate(_verdict_payload(findings=[_finding(line=line)]))


def test_a_positive_finding_line_is_accepted() -> None:
    """A line that exists in the file is accepted."""
    verdict = _validate(_verdict_payload(findings=[_finding(line=7)]))
    assert verdict.findings[0].line == 7


def test_a_probe_result_name_that_is_not_a_string_fails_closed() -> None:
    """A numeric probe name must raise ValueError, never TypeError."""
    from scripts.review_support import as_probe_result_record

    with pytest.raises(ValueError):
        as_probe_result_record(_probe_result(name=123), "probe")


@pytest.mark.parametrize("bad_name", [123, None, ["invariants"]])
def test_every_non_string_probe_name_fails_closed(bad_name: object) -> None:
    """Strict string typing refuses every non-string probe name."""
    from scripts.review_support import as_probe_result_record

    with pytest.raises(ValueError):
        as_probe_result_record(_probe_result(name=bad_name), "probe")


def test_a_numeric_probe_name_never_escapes_the_review_gate(tmp_path: Path) -> None:
    """The review gate writes a failure verdict instead of crashing on a TypeError."""
    from scripts.agent_review import _load_probe_artifacts

    artifact = _artifact("invariants", {"passed": True, "tests": []})
    artifact["result"] = _probe_result(name=123)
    (tmp_path / "invariants.json").write_text(json.dumps(artifact), encoding="utf-8")
    with pytest.raises(ValueError):
        _load_probe_artifacts(tmp_path, ("invariants",))


@pytest.mark.parametrize(
    "data",
    [
        {"changed_files": []},
        {"base_sha": "a" * 40, "head_sha": "b" * 40, "changed_files": []},
        {"base_sha": "a" * 40, "head_sha": "b" * 40, "changed_files": [], "diff": "", "extra": 1},
    ],
)
def test_structural_diff_data_with_the_wrong_shape_is_refused(data: object) -> None:
    """Structural-diff data must carry exactly the four declared fields."""
    from scripts.review_support import validate_probe_artifact

    with pytest.raises(ValueError):
        validate_probe_artifact("structural-diff", _artifact("structural-diff", data))


def test_structural_diff_data_with_the_right_shape_is_accepted() -> None:
    """A complete structural-diff payload validates into the typed variant."""
    from scripts.review_support import validate_probe_artifact
    from tests._support._review_contract import StructuralDiffArtifact

    artifact = _artifact(
        "structural-diff",
        {"base_sha": "a" * 40, "head_sha": "b" * 40, "changed_files": ["x.py"], "diff": "d"},
    )
    validated = validate_probe_artifact("structural-diff", artifact)
    assert isinstance(validated, StructuralDiffArtifact)
    assert validated.data.changed_files == ["x.py"]


@pytest.mark.parametrize(
    "data",
    [
        {},
        {"passed": "yes", "tests": []},
        {"passed": True, "tests": [1]},
        {"passed": True, "tests": [], "extra": True},
    ],
)
def test_invariants_data_with_the_wrong_shape_is_refused(data: object) -> None:
    """Invariants data must be exactly a boolean flag plus a string test list."""
    from scripts.review_support import validate_probe_artifact

    with pytest.raises(ValueError):
        validate_probe_artifact("invariants", _artifact("invariants", data))


@pytest.mark.parametrize(
    "data",
    [
        {"run_id": 1, "gates": {}},
        {"run_id": "1", "gates": {"ci": {"conclusion": "success"}}},
        {"run_id": "1", "gates": {"ci": {"conclusion": "success", "status": "completed", "extra": 1}}},
    ],
)
def test_ci_gates_data_with_the_wrong_shape_is_refused(data: object) -> None:
    """CI-gate data must carry a numeric-string run id and complete gate entries."""
    from scripts.review_support import validate_probe_artifact

    with pytest.raises(ValueError):
        validate_probe_artifact("ci-gates", _artifact("ci-gates", data))


def test_ci_gates_data_with_the_right_shape_is_accepted() -> None:
    """A complete ci-gates payload validates into the typed variant."""
    from scripts.review_support import validate_probe_artifact
    from tests._support._review_contract import CiGatesArtifact

    artifact = _artifact(
        "ci-gates",
        {"run_id": "42", "gates": {"CI": {"conclusion": "success", "status": "completed"}}},
    )
    validated = validate_probe_artifact("ci-gates", artifact)
    assert isinstance(validated, CiGatesArtifact)
    assert validated.data.run_id == "42"


def test_a_probe_artifact_with_an_unknown_name_is_refused() -> None:
    """An artifact whose name is outside the allowlist is refused."""
    from scripts.review_support import validate_probe_artifact

    with pytest.raises(ValueError):
        validate_probe_artifact("mystery-probe", _artifact("mystery-probe", {}))


def test_an_unknown_artifact_name_is_refused_by_its_tag_not_its_body() -> None:
    """RED: a name outside the union. QUIET: every real probe shape renders.
    DISTINGUISH: unknown-name names the expected tags; malformed-body names a
    missing field, and the two messages never cross.
    """
    from scripts.review_support import validate_probe_artifact

    with pytest.raises(ValueError) as unknown:
        validate_probe_artifact("mystery-probe", _artifact("mystery-probe", {}))
    unknown_message = str(unknown.value)
    assert "expected tags" in unknown_message
    assert "mystery-probe" in unknown_message
    assert "Field required" not in unknown_message

    malformed_artifact = _artifact("structural-diff", {"changed_files": []})
    with pytest.raises(ValueError) as malformed:
        validate_probe_artifact("structural-diff", malformed_artifact)
    malformed_message = str(malformed.value)
    assert "Field required" in malformed_message
    assert "expected tags" not in malformed_message
    assert malformed_message != unknown_message


def test_an_artifact_filed_under_another_probes_name_is_refused() -> None:
    """A payload's tag must equal the probe slot it was loaded from."""
    from scripts.review_support import validate_probe_artifact

    ci_payload = _artifact("ci-gates", {"run_id": "42", "gates": {}})
    with pytest.raises(ValueError, match="name does not match"):
        validate_probe_artifact("invariants", ci_payload)


def _blank_payload(kind: str) -> None:
    """Validate one payload whose named field holds only spaces."""
    from scripts.review_support import as_probe_result_record

    blank = "   "
    if kind == "stdout_path":
        as_probe_result_record(_probe_result(stdout_path=blank), "probe")
    elif kind == "summary":
        _validate(_verdict_payload(summary=blank))
    else:
        _validate(_verdict_payload(findings=[_finding(**{kind: blank})]))


@pytest.mark.parametrize("kind", ["file", "rule", "summary", "stdout_path"])
def test_every_whitespace_only_field_is_refused(kind: str) -> None:
    """A whitespace-only value clears the length floor but names nothing."""
    with pytest.raises(ValueError, match="non-empty string"):
        _blank_payload(kind)


@pytest.mark.parametrize(
    "bad_digest",
    ["a" * 63, "g" * 64, "A" * 64, "a" * 64 + "\n"],
)
def test_a_probe_digest_that_is_not_sha256_is_refused(bad_digest: str) -> None:
    """A digest must be exactly 64 lowercase hex characters."""
    from scripts.review_support import as_probe_result_record

    with pytest.raises(ValueError):
        as_probe_result_record(_probe_result(stdout_sha256=bad_digest), "probe")


@pytest.mark.parametrize("bad_exit", [True, "0", 0.5, None])
def test_a_probe_exit_code_that_is_not_an_integer_is_refused(bad_exit: object) -> None:
    """A boolean or a string is not an exit code."""
    from scripts.review_support import as_probe_result_record

    with pytest.raises(ValueError):
        as_probe_result_record(_probe_result(exit_code=bad_exit), "probe")


def test_a_probe_argv_that_is_not_a_string_list_is_refused() -> None:
    """argv entries must all be strings."""
    from scripts.review_support import as_probe_result_record

    with pytest.raises(ValueError):
        as_probe_result_record(_probe_result(argv=["probe", 1]), "probe")


@pytest.mark.parametrize("index", range(len(_SEVERITY_BY_INDEX)))
def test_every_declared_severity_is_accepted(index: int) -> None:
    """Each registered severity validates."""
    verdict = _validate(_verdict_payload(findings=[_finding(severity=_SEVERITY_BY_INDEX[index])]))
    assert verdict.findings[0].severity == _SEVERITY_BY_INDEX[index]


@pytest.mark.parametrize("severity", ["P4", "p1", "", "critical"])
def test_an_unknown_severity_is_refused(severity: str) -> None:
    """Anything outside the declared severities is refused."""
    with pytest.raises(ValueError):
        _validate(_verdict_payload(findings=[_finding(severity=severity)]))


@pytest.mark.parametrize("index", range(len(_CONFIDENCE_BY_INDEX)))
def test_every_declared_confidence_is_accepted(index: int) -> None:
    """Each registered confidence validates."""
    verdict = _validate(_verdict_payload(findings=[_finding(confidence=_CONFIDENCE_BY_INDEX[index])]))
    assert verdict.findings[0].confidence == _CONFIDENCE_BY_INDEX[index]


@pytest.mark.parametrize("confidence", ["Certain", "high", "", "100%"])
def test_an_unknown_confidence_is_refused(confidence: str) -> None:
    """Anything outside the declared confidences is refused."""
    with pytest.raises(ValueError):
        _validate(_verdict_payload(findings=[_finding(confidence=confidence)]))


def _publish(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> dict[str, object]:
    from scripts import agent_review

    calls: list[dict[str, object]] = []

    def fake_post(
        url: str, *, json: object, headers: dict[str, str], timeout: float, follow_redirects: bool
    ) -> httpx.Response:
        calls.append({"url": url, "json": json, "headers": headers})
        return httpx.Response(201, json={}, request=httpx.Request("POST", url))

    def fake_get(
        url: str, *, headers: dict[str, str], timeout: float, follow_redirects: bool
    ) -> httpx.Response:
        return httpx.Response(200, json={"head": {"sha": "abc123"}}, request=httpx.Request("GET", url))

    monkeypatch.setattr(httpx, "post", fake_post)
    monkeypatch.setattr(httpx, "get", fake_get)
    monkeypatch.setenv("GITHUB_REPOSITORY", "owner/repository")
    verdict_path = tmp_path / "verdict.json"
    verdict_path.write_text(
        json.dumps({"verdict": "APPROVE", "findings": [_finding()], "summary": "ok"}), encoding="utf-8"
    )
    assert agent_review.publish_check(verdict_path, "token", 1, "abc123") == 0
    return calls[0]


def test_publish_check_keeps_the_declared_finding_field_order(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The check-run text must serialize fields in the declared order."""
    request = _publish(tmp_path, monkeypatch)
    body = request["json"]
    assert isinstance(body, dict)
    output = body["output"]
    assert isinstance(output, dict)
    text = output["text"]
    assert isinstance(text, str)
    first = json.loads(text)[0]
    assert list(first) == ["file", "line", "severity", "rule", "rationale", "confidence"]
