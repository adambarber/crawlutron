"""The dependency audit must judge the whole lock by report content, never by an exit code."""

from __future__ import annotations

import json
import pathlib
import tomllib

import pytest
import yaml

from scripts.dependency_audit import (
    ADVISORIES,
    CLEAN,
    CLOSURE_EMPTY,
    CLOSURE_TRUNCATED,
    FEED_UNAVAILABLE,
    REPORT_INCOMPLETE,
    locked_names,
    main,
    requirements,
    verdict,
)
from tests._walk_primitives import read_file_text
from tests.chokepoint_paths import REPO_ROOT

WORKFLOW_PATH = REPO_ROOT / ".github" / "workflows" / "ci.yml"
LOCK_PATH = REPO_ROOT / "uv.lock"
MANIFEST_PATH = REPO_ROOT / "pyproject.toml"

#: A lock whose dev-only entry the old `--no-dev` export could never show the audit.
LOCK_TEXT = (
    "version = 1\n"
    '[[package]]\nname = "runtime-dep"\nversion = "1.0.0"\nsource = { registry = "x" }\n'
    '[[package]]\nname = "dev-only-dep"\nversion = "2.0.0"\nsource = { registry = "x" }\n'
    '[[package]]\nname = "crawlutron"\nversion = "0.1.0"\nsource = { editable = "." }\n'
)


def _report(entries: dict[str, list[dict[str, object]]]) -> str:
    """pip-audit's report shape for ``{name: advisories}``."""
    return json.dumps(
        {
            "dependencies": [
                {"name": name, "version": "1.0.0", "vulns": advisories}
                for name, advisories in entries.items()
            ]
        }
    )


def test_the_truncated_export_names_each_missing_distribution() -> None:
    """A lock entry the export never emitted is reported by name and counted.

    Mutant: ``truncation`` returning ``[]`` turns the dev-closure hole green again.
    """
    marker, lines = verdict(
        {"runtime-dep", "dev-only-dep"},
        [("runtime-dep", "1.0.0", "")],
        _report({"runtime-dep": []}),
    )
    assert marker == CLOSURE_TRUNCATED
    assert lines[0].startswith("1 of 2 locked distributions are absent from the export")
    assert "dev-only-dep" in lines[0]
    assert not any("runtime-dep" in line for line in lines), "the exported package is not missing"


def test_an_empty_lock_is_never_clean() -> None:
    """Nothing locked means nothing audited: a clean verdict would cover no distribution."""
    marker, lines = verdict(set(), [], _report({}))
    assert marker == CLOSURE_EMPTY
    assert "covers anything" in lines[0]


@pytest.mark.parametrize(
    "report_text", [None, "", "{not json", '{"error": "no feed"}', '{"dependencies": 3}']
)
def test_a_missing_or_malformed_report_is_never_clean(report_text: str | None) -> None:
    """A dead advisory feed must not read as a clean closure.

    Mutant: treating an unparseable report as ``{}`` yields CLEAN over a dead feed.
    """
    marker, _lines = verdict({"runtime-dep"}, [("runtime-dep", "1.0.0", "")], report_text)
    assert marker == FEED_UNAVAILABLE


def test_a_report_that_skips_a_plain_package_is_incomplete() -> None:
    """An exported package with no platform marker and no report row was never audited.

    Mutant: dropping the accounting check lets a truncated report pass as clean.
    """
    marker, lines = verdict(
        {"runtime-dep", "other-dep"},
        [("runtime-dep", "1.0.0", ""), ("other-dep", "1.0.0", "")],
        _report({"runtime-dep": []}),
    )
    assert marker == REPORT_INCOMPLETE
    assert "other-dep" in lines[0]


def test_a_platform_marked_package_may_be_absent_from_the_report() -> None:
    """The other side of the same shape: a marker IS why pip-audit skipped it.

    Mutant: dropping the marker exclusion reds every platform-marked export.
    """
    marker, lines = verdict(
        {"ansicon", "colorama"},
        [
            ("ansicon", "1.89.0", "sys_platform == 'win32'"),
            ("colorama", "0.4.6", "sys_platform == 'win32'"),
        ],
        _report({}),
    )
    assert marker == CLEAN
    assert lines == ["0 advisories across 2 exported packages"]


def test_advisories_are_named_with_their_published_fix() -> None:
    """Every advisory names the distribution, its version, the id and the fix."""
    marker, lines = verdict(
        {"filelock"},
        [("filelock", "1.0.0", "")],
        _report({"filelock": [{"id": "CVE-0000-1", "fix_versions": ["9.9.9"]}]}),
    )
    assert marker == ADVISORIES
    assert lines[0] == "1 advisories inside the audited closure"
    assert lines[1] == "filelock==1.0.0: CVE-0000-1 (fixed in 9.9.9)"


def test_an_unpublished_fix_is_stated_rather_than_left_blank() -> None:
    """An advisory with no fix version says so instead of printing an empty pair."""
    _marker, lines = verdict(
        {"filelock"},
        [("filelock", "1.0.0", "")],
        _report({"filelock": [{"id": "CVE-0000-2", "fix_versions": []}]}),
    )
    assert "(fixed in no published fix)" in lines[1]


def test_the_clean_verdict_exits_zero_and_a_hole_exits_non_zero(tmp_path: pathlib.Path) -> None:
    """The gate's exit status follows its content marker, both ways."""
    lock = tmp_path / "uv.lock"
    lock.write_text(LOCK_TEXT, encoding="utf-8")
    export = tmp_path / "export.txt"
    export.write_text("runtime-dep==1.0.0\ndev-only-dep==2.0.0\n", encoding="utf-8")
    report = tmp_path / "audit.json"
    report.write_text(_report({"runtime-dep": [], "dev-only-dep": []}), encoding="utf-8")
    assert main(["audit", "--lock", str(lock), "--export", str(export), "--report", str(report)]) == 0
    export.write_text("runtime-dep==1.0.0\n", encoding="utf-8")
    assert main(["audit", "--lock", str(lock), "--export", str(export), "--report", str(report)]) == 1


def test_a_workspace_project_is_not_a_dependency_to_audit() -> None:
    """Editable and virtual lock entries are the workspace itself, never audited."""
    names = locked_names(LOCK_TEXT)
    assert names == {"runtime-dep", "dev-only-dep"}


def test_hashes_and_comments_are_skipped_but_an_unpinned_line_is_refused() -> None:
    """A line the audit cannot pin would be silently dropped, so it fails closed."""
    parsed = requirements(
        "# via uv\nruntime-dep==1.0.0 \\\n    --hash=sha256:abc\nother-dep==2.0.0 ; sys_platform == 'win32'\n"
    )
    assert [(name, marker) for name, _version, marker in parsed] == [
        ("runtime-dep", ""),
        ("other-dep", "sys_platform == 'win32'"),
    ]
    with pytest.raises(ValueError, match="unpinned requirement"):
        requirements("unpinned-dep\n")


def _audit_job() -> dict[str, object]:
    document = yaml.safe_load(read_file_text(WORKFLOW_PATH))
    assert isinstance(document, dict), "ci.yml is not a workflow"
    jobs = document.get("jobs")
    assert isinstance(jobs, dict), "ci.yml declares no jobs"
    job = jobs.get("audit")
    assert isinstance(job, dict), "ci.yml declares no audit job"
    return job


def _audit_script() -> str:
    """The audit job's executable lines; a comment can name a flag without running it."""
    steps = _audit_job().get("steps")
    assert isinstance(steps, list), "the audit job declares no steps"
    lines = [
        line
        for step in steps
        if isinstance(step, dict) and "run" in step
        for line in str(step["run"]).splitlines()
        if not line.strip().startswith("#")
    ]
    assert lines, "the audit job runs nothing"
    return "\n".join(lines)


def test_the_audit_job_exports_every_extra_the_manifest_declares() -> None:
    """The export must carry the whole lock, extras included, so no advisory can hide.

    Mutant: restoring ``--no-dev`` (or dropping ``--all-extras``) reds this.
    """
    manifest = tomllib.loads(read_file_text(MANIFEST_PATH))
    extras = manifest.get("project", {}).get("optional-dependencies")
    assert isinstance(extras, dict) and extras, "the manifest declares no extras to cover"
    script = _audit_script()
    assert "--all-extras" in script
    assert "--no-dev" not in script
    assert "scripts.dependency_audit" in script


def test_every_declared_extra_distribution_is_in_the_lock() -> None:
    """An extra the lock never resolved is an extra the audit cannot ever see."""
    manifest = tomllib.loads(read_file_text(MANIFEST_PATH))
    extras = manifest["project"]["optional-dependencies"]
    locked = locked_names(read_file_text(LOCK_PATH))
    declared = {
        requirement.split("==")[0].split(">=")[0].split("[")[0].strip().lower()
        for requirements in extras.values()
        for requirement in requirements
    }
    assert not (declared - locked), f"declared but not locked: {sorted(declared - locked)}"


def test_the_report_gate_runs_after_pip_audit_wrote_the_report() -> None:
    """Judging the report before pip-audit writes it would make the job red every time."""
    script = _audit_script()
    assert script.index("pip-audit") < script.index("scripts.dependency_audit")


def test_the_audit_never_reads_pip_audits_exit_status_as_a_verdict() -> None:
    """Advisories and a dead feed share exit 1, so the status cannot be the verdict."""
    script = _audit_script()
    assert "--format json" in script and "-o " in script
    assert "pip-audit exited non-zero" in script, "the workflow must say why the status is unused"


def test_the_audit_never_asks_pip_to_resolve_the_export() -> None:
    """Pip resolution cannot see sdist-only locked distributions under binary-only installs.

    Mutant: removing ``--disable-pip`` makes pip-audit resolve through pip and write no report.
    """
    script = _audit_script()
    pip_audit_lines = [line for line in script.splitlines() if "pip-audit" in line]
    assert pip_audit_lines, "the audit job must run pip-audit"
    assert any("--disable-pip" in line for line in pip_audit_lines), (
        "the hashed whole-lock export must be audited without pip resolution"
    )
