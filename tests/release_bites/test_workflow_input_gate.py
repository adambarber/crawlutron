"""Behavioral test for the workflow action-input drift gate.

An unknown `with:` input is refused, naming file and line. The vendored
manifest snapshot is the sole source of truth.
"""

from __future__ import annotations

import shutil
import sys
from pathlib import Path

from tests.chokepoint_paths import REPO_ROOT

SCRIPTS = REPO_ROOT / "scripts"
if str(SCRIPTS) not in sys.path:
    sys.path.insert(0, str(SCRIPTS))

import workflow_input_gate
from workflow_input_gate import check_workflow

from scripts.pin_verify import load_registry

_REGISTRY = load_registry()
SCORECARD_SHA = _REGISTRY["ossf/scorecard-action"][1]
CHECKOUT_SHA = _REGISTRY["actions/checkout"][1]
CACHE_SHA = _REGISTRY["actions/cache"][1]


def _workflow_with_image() -> str:
    return (
        "name: score\n"
        "on: push\n"
        "jobs:\n"
        "  analysis:\n"
        "    runs-on: ubuntu-24.04\n"
        "    steps:\n"
        f"      - uses: actions/checkout@{CHECKOUT_SHA}\n"
        f"      - uses: ossf/scorecard-action@{SCORECARD_SHA}\n"
        "        with:\n"
        "          results_file: results.sarif\n"
        "          results_format: sarif\n"
        "          image: ghcr.io/ossf/scorecard-action@sha256:deadbeef\n"
    )


def _workflow_clean() -> str:
    return (
        "name: score\n"
        "on: push\n"
        "jobs:\n"
        "  analysis:\n"
        "    runs-on: ubuntu-24.04\n"
        "    steps:\n"
        f"      - uses: actions/checkout@{CHECKOUT_SHA}\n"
        f"      - uses: ossf/scorecard-action@{SCORECARD_SHA}\n"
        "        with:\n"
        "          results_file: results.sarif\n"
        "          results_format: sarif\n"
    )


def _workflow_no_with() -> str:
    return (
        "name: score\n"
        "on: push\n"
        "jobs:\n"
        "  analysis:\n"
        "    runs-on: ubuntu-24.04\n"
        "    steps:\n"
        f"      - uses: ossf/scorecard-action@{SCORECARD_SHA}\n"
    )


def _gate_root(tmp_path: Path) -> Path:
    root = tmp_path / "gate_root"
    (root / ".github" / "workflows").mkdir(parents=True)
    shutil.copytree(REPO_ROOT / ".github" / "action-snapshots", root / ".github" / "action-snapshots")
    return root


def test_unknown_with_input_refuses_naming_file_and_line(tmp_path: Path):
    root = _gate_root(tmp_path)
    wf = root / ".github" / "workflows" / "scorecard_image.yml"
    wf.write_text(_workflow_with_image(), encoding="utf-8")
    errors = check_workflow(wf, root)
    assert errors, "expected the unknown input to be refused"
    assert any("image" in e and "scorecard_image.yml" in e for e in errors), errors


def test_wrong_case_key_is_unknown(tmp_path: Path):
    root = _gate_root(tmp_path)
    wf = root / ".github" / "workflows" / "scorecard_case.yml"
    wf.write_text(
        _workflow_clean().replace("results_file: results.sarif", "RESULTS_FILE: results.sarif"),
        encoding="utf-8",
    )
    errors = check_workflow(wf, root)
    assert any("RESULTS_FILE" in e for e in errors), errors


def test_action_with_no_with_passes(tmp_path: Path):
    root = _gate_root(tmp_path)
    wf = root / ".github" / "workflows" / "scorecard_nowith.yml"
    wf.write_text(_workflow_no_with(), encoding="utf-8")
    errors = check_workflow(wf, root)
    assert errors == [], errors


def test_clean_scorecard_passes(tmp_path: Path):
    root = _gate_root(tmp_path)
    wf = root / ".github" / "workflows" / "scorecard_clean.yml"
    wf.write_text(_workflow_clean(), encoding="utf-8")
    errors = check_workflow(wf, root)
    assert errors == [], errors


def test_composite_action_steps_are_scanned(tmp_path: Path):
    root = _gate_root(tmp_path)
    composite = root / ".github" / "actions" / "leaky" / "action.yml"
    composite.parent.mkdir(parents=True)
    composite.write_text(
        "name: leaky\n"
        "runs:\n"
        "  using: composite\n"
        "  steps:\n"
        f"    - uses: actions/cache@{CACHE_SHA}\n"
        "      with:\n"
        "        path: ~/.cache/x\n"
        "        cache-typo: value\n",
        encoding="utf-8",
    )
    errors = check_workflow(composite, root)
    assert any("action.yml:8" in e and "cache-typo" in e for e in errors), errors


def test_dunder_key_is_refused(tmp_path: Path):
    root = _gate_root(tmp_path)
    wf = root / ".github" / "workflows" / "dunder.yml"
    wf.write_text(
        _workflow_clean().replace("results_file: results.sarif", "__surprise: anything"),
        encoding="utf-8",
    )
    errors = check_workflow(wf, root)
    assert any("__surprise" in e for e in errors), errors


def _write_callee(root: Path) -> None:
    callee = root / ".github" / "workflows" / "callee.yml"
    callee.write_text(
        "on:\n  workflow_call:\n    inputs:\n      name:\n        type: string\n",
        encoding="utf-8",
    )


def _job_level_caller(keys: dict[str, str], callee: str = "callee.yml") -> str:
    body = "".join(f"      {key}: {value}\n" for key, value in keys.items())
    return (
        f"name: caller\non: push\njobs:\n  one:\n    uses: $/.github/workflows/{callee}\n    with:\n" + body
    )


def _job_level_caller_repo(tmp_path: Path, keys: dict[str, str]) -> tuple[Path, Path]:
    root = _gate_root(tmp_path)
    _write_callee(root)
    caller = root / ".github" / "workflows" / "caller.yml"
    caller.write_text(_job_level_caller(keys), encoding="utf-8")
    return root, caller


def test_job_level_reusable_workflow_unknown_input_refused(tmp_path: Path):
    root, caller = _job_level_caller_repo(tmp_path, {"name": "ok", "bogus": "value"})
    errors = check_workflow(caller, root)
    assert any("caller.yml:8" in e and "bogus" in e for e in errors), errors


def test_job_level_reusable_workflow_valid_input_passes(tmp_path: Path):
    root, caller = _job_level_caller_repo(tmp_path, {"name": "ok"})
    assert check_workflow(caller, root) == []


def test_job_level_reusable_workflow_missing_file_refuses(tmp_path: Path):
    root = _gate_root(tmp_path)
    caller = root / ".github" / "workflows" / "caller_missing_job.yml"
    caller.write_text(
        "name: caller\n"
        "on: push\n"
        "jobs:\n"
        "  one:\n"
        "    uses: $/.github/workflows/nonexistent.yml\n"
        "    with:\n"
        "      bogus: value\n",
        encoding="utf-8",
    )
    errors = check_workflow(caller, root)
    assert any("nonexistent" in e for e in errors), errors


def test_step_level_reusable_workflow_unknown_input_refused(tmp_path: Path):
    root = _gate_root(tmp_path)
    _write_callee(root)
    caller = root / ".github" / "workflows" / "caller_step.yml"
    caller.write_text(
        "name: caller\n"
        "on: push\n"
        "jobs:\n"
        "  one:\n"
        "    runs-on: ubuntu-24.04\n"
        "    steps:\n"
        "      - uses: $/.github/workflows/callee.yml\n"
        "        with:\n"
        "          bogus: value\n",
        encoding="utf-8",
    )
    errors = check_workflow(caller, root)
    assert any("bogus" in e for e in errors), errors


def test_live_released_workflow_schema_is_admitted(tmp_path: Path):
    """release.yml's real job-level call validates against released.yml's live schema."""
    root = _gate_root(tmp_path)
    workflows = root / ".github" / "workflows"
    shutil.copy(REPO_ROOT / ".github" / "workflows" / "released.yml", workflows / "released.yml")
    caller = workflows / "caller.yml"
    caller.write_text(_job_level_caller({"tag": ""}, "released.yml"), encoding="utf-8")
    assert check_workflow(caller, root) == []
    caller.write_text(_job_level_caller({"tagz": ""}, "released.yml"), encoding="utf-8")
    errors = check_workflow(caller, root)
    assert any("caller.yml" in e and "tagz" in e for e in errors), errors


def test_live_repo_workflows_have_no_unchecked_calls():
    assert workflow_input_gate.main() == 0


def test_local_action_missing_manifest_refuses(tmp_path: Path):
    root = _gate_root(tmp_path)
    wf = root / ".github" / "workflows" / "local_missing.yml"
    wf.write_text(
        "name: local\n"
        "on: push\n"
        "jobs:\n"
        "  one:\n"
        "    runs-on: ubuntu-24.04\n"
        "    steps:\n"
        "      - uses: $/.github/actions/missing/action.yml\n"
        "        with:\n"
        "          bogus: value\n",
        encoding="utf-8",
    )
    errors = check_workflow(wf, root)
    assert errors, "expected the missing local manifest to be refused"
    assert any("missing" in e and "action.yml" in e for e in errors), errors


def test_reusable_workflow_missing_file_refuses(tmp_path: Path):
    root = _gate_root(tmp_path)
    caller = root / ".github" / "workflows" / "caller_missing.yml"
    caller.write_text(
        "name: caller\n"
        "on: push\n"
        "jobs:\n"
        "  one:\n"
        "    runs-on: ubuntu-24.04\n"
        "    steps:\n"
        "      - uses: $/.github/workflows/nonexistent.yml\n"
        "        with:\n"
        "          bogus: value\n",
        encoding="utf-8",
    )
    errors = check_workflow(caller, root)
    assert errors, "expected the missing reusable-workflow file to be refused"
    assert any("nonexistent" in e for e in errors), errors
