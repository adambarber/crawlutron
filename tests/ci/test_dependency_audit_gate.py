"""The dependency audit must judge the whole lock by report content, never by an exit code."""

from __future__ import annotations

import json
import pathlib
import re
import tomllib
from collections.abc import Mapping
from datetime import timedelta

import pytest
import yaml

from scripts.dependency_audit import (
    ADMIT_EXPIRY,
    ADVISORIES,
    CLEAN,
    CLOSURE_DRIFT,
    CLOSURE_EMPTY,
    CLOSURE_TRUNCATED,
    FEED_UNAVAILABLE,
    INPUT_REFUSED,
    REPORT_INCOMPLETE,
    locked_distributions,
    main,
    requirements,
    unhashed,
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

#: The real report path the workflow writes and reads, extracted from its own script.
_REPORT_FLAG = re.compile(r"-o\s+\"?(\S+?audit\.json)\"?")
_REPORT_ARGUMENT = re.compile(r"--report\s+\"?(\S+?audit\.json)\"?")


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
        {"runtime-dep": "1.0.0", "dev-only-dep": "2.0.0"},
        [("runtime-dep", "1.0.0", "")],
        _report({"runtime-dep": []}),
    )
    assert marker == CLOSURE_TRUNCATED
    assert lines[0].startswith("1 of 2 locked distributions are absent from the export")
    assert "dev-only-dep" in lines[0]
    assert not any("runtime-dep" in line for line in lines), "the exported package is not missing"


def test_an_empty_lock_is_never_clean() -> None:
    """Nothing locked means nothing audited: a clean verdict would cover no distribution."""
    marker, lines = verdict({}, [], _report({}))
    assert marker == CLOSURE_EMPTY
    assert "covers anything" in lines[0]


def test_an_export_at_another_version_is_drift_not_clean() -> None:
    """The same name at a different version is a different closure, and must not read clean.

    Mutant: comparing name sets alone (the pre-fix ``truncation``) reports CLEAN here.
    """
    marker, lines = verdict(
        {"runtime-dep": "2.0.0"}, [("runtime-dep", "1.0.0", "")], _report({"runtime-dep": []})
    )
    assert marker == CLOSURE_DRIFT
    assert lines[1] == "runtime-dep: lock 2.0.0 != export 1.0.0"


def test_one_name_pinned_twice_in_the_export_is_drift() -> None:
    """A dict comprehension keeps the last of a duplicated name, hiding an ambiguity."""
    marker, lines = verdict(
        {"runtime-dep": "1.0.0"},
        [("runtime-dep", "1.0.0", ""), ("runtime-dep", "2.0.0", "")],
        _report({"runtime-dep": []}),
    )
    assert marker == CLOSURE_DRIFT
    assert lines[1] == "runtime-dep: the export pins both 1.0.0 and 2.0.0"


def test_a_name_the_export_carries_but_the_lock_never_pins_is_drift() -> None:
    """The closure is bidirectional: an unlocked export name was audited, but for nobody.

    RED input: lock ``a``, export ``a`` plus ``z``, report carrying ``z`` -- CLEAN while
    ``pinned is None`` was a skip. Mutant: restore the guarded compare and this row goes green.
    """
    marker, lines = verdict(
        {"runtime-dep": "1.0.0"},
        [("runtime-dep", "1.0.0", ""), ("unlocked-dep", "9.0.0", "")],
        _report({"runtime-dep": [], "unlocked-dep": []}),
    )
    assert marker == CLOSURE_DRIFT
    assert "unlocked-dep: exported, but the lock pins no such distribution" in lines


def test_matching_versions_stay_clean() -> None:
    """The other side of drift: agreeing name and version pairs are the quiet case."""
    marker, lines = verdict(
        {"runtime-dep": "1.0.0", "dev-only-dep": "2.0.0"},
        [("runtime-dep", "1.0.0", ""), ("dev-only-dep", "2.0.0", "")],
        _report({"runtime-dep": [], "dev-only-dep": []}),
    )
    assert marker == CLEAN
    assert lines == ["0 advisories across 2 exported packages"]


@pytest.mark.parametrize(
    "report_text", [None, "", "{not json", '{"error": "no feed"}', '{"dependencies": 3}']
)
def test_a_missing_or_malformed_report_is_never_clean(report_text: str | None) -> None:
    """A dead advisory feed must not read as a clean closure.

    Mutant: treating an unparseable report as ``{}`` yields CLEAN over a dead feed.
    """
    marker, _lines = verdict({"runtime-dep": "1.0.0"}, [("runtime-dep", "1.0.0", "")], report_text)
    assert marker == FEED_UNAVAILABLE


def test_a_report_that_skips_a_plain_package_is_incomplete() -> None:
    """An exported package with no platform marker and no report row was never audited.

    Mutant: dropping the accounting check lets a truncated report pass as clean.
    """
    marker, lines = verdict(
        {"runtime-dep": "1.0.0", "other-dep": "1.0.0"},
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
        {"ansicon": "1.89.0", "colorama": "0.4.6"},
        [
            ("ansicon", "1.89.0", "sys_platform == 'win32'"),
            ("colorama", "0.4.6", "sys_platform == 'win32'"),
        ],
        _report({}),
    )
    assert marker == CLEAN
    assert lines == ["0 advisories across 2 exported packages"]


def test_a_marker_never_excuses_a_package_the_report_did_see() -> None:
    """A marker explains a MISSING row, never a finding: an advisory still reports.

    Mutant: skipping marker-carrying names from ``advisory_lines`` silences this row.
    """
    marker, lines = verdict(
        {"colorama": "0.4.6"},
        [("colorama", "0.4.6", "sys_platform == 'win32'")],
        _report({"colorama": [{"id": "CVE-0000-3", "fix_versions": ["0.4.7"]}]}),
    )
    assert marker == ADVISORIES
    assert lines[1] == "colorama==0.4.6: CVE-0000-3 (fixed in 0.4.7)"


def test_advisories_are_named_with_their_published_fix() -> None:
    """Every advisory names the distribution, its version, the id and the fix."""
    marker, lines = verdict(
        {"filelock": "1.0.0"},
        [("filelock", "1.0.0", "")],
        _report({"filelock": [{"id": "CVE-0000-1", "fix_versions": ["9.9.9"]}]}),
    )
    assert marker == ADVISORIES
    assert lines[0] == "1 advisories inside the audited closure"
    assert lines[1] == "filelock==1.0.0: CVE-0000-1 (fixed in 9.9.9)"


def test_an_unpublished_fix_is_stated_rather_than_left_blank() -> None:
    """An advisory with no fix version says so instead of printing an empty pair."""
    _marker, lines = verdict(
        {"filelock": "1.0.0"},
        [("filelock", "1.0.0", "")],
        _report({"filelock": [{"id": "CVE-0000-2", "fix_versions": []}]}),
    )
    assert "(fixed in no published fix)" in lines[1]


def _orjson_report(*ids: str) -> str:
    """The orjson 3.13.0 report shape: advisories with no published fix."""
    return _report({"orjson": [{"id": advisory_id, "fix_versions": []} for advisory_id in ids]})


def test_admitted_orjson_advisories_read_clean_until_expiry() -> None:
    """The four admitted PYSECs on orjson 3.13.0 read clean, named in the evidence.

    Mutant: dropping the version from the admit tuple admits every orjson.
    """
    ids = ("PYSEC-2026-4403", "PYSEC-2026-4404", "PYSEC-2026-4405", "PYSEC-2026-4406")
    marker, lines = verdict(
        {"orjson": "3.13.0"}, [("orjson", "3.13.0", "")], _orjson_report(*ids), today=ADMIT_EXPIRY
    )
    assert marker == CLEAN
    assert lines[1].startswith("4 admitted advisories until")
    assert "PYSEC-2026-4403" in lines[1]


def test_the_admit_expires_loudly() -> None:
    """One day past expiry the same rows report, and the evidence says why.

    Mutant: an admit with no date check stays clean forever.
    """
    marker, lines = verdict(
        {"orjson": "3.13.0"},
        [("orjson", "3.13.0", "")],
        _orjson_report("PYSEC-2026-4403"),
        today=ADMIT_EXPIRY + timedelta(days=1),
    )
    assert marker == ADVISORIES
    assert any(line.startswith("admit expired") for line in lines)


def test_the_admit_never_covers_another_version_or_package_or_id() -> None:
    """Other version, other package, new id: each reports on its own.

    Mutant: admitting by package name alone quiets all three rows.
    """
    cases = [
        ({"orjson": "3.12.0"}, [("orjson", "3.12.0", "")], _orjson_report("PYSEC-2026-4403")),
        (
            {"other": "1.0.0"},
            [("other", "1.0.0", "")],
            _report({"other": [{"id": "PYSEC-2026-4403", "fix_versions": []}]}),
        ),
        ({"orjson": "3.13.0"}, [("orjson", "3.13.0", "")], _orjson_report("PYSEC-2026-9999")),
    ]
    for locked, found, report in cases:
        marker, _lines = verdict(locked, found, report, today=ADMIT_EXPIRY)
        assert marker == ADVISORIES


def test_an_unadmitted_advisory_reports_beside_admitted_ones() -> None:
    """A new orjson advisory reports while the admitted four stay noted.

    Mutant: counting admitted rows in the headline hides the new one.
    """
    marker, lines = verdict(
        {"orjson": "3.13.0"},
        [("orjson", "3.13.0", "")],
        _orjson_report("PYSEC-2026-4403", "PYSEC-2026-9999"),
        today=ADMIT_EXPIRY,
    )
    assert marker == ADVISORIES
    assert lines[0] == "1 advisories inside the audited closure"
    assert lines[1].startswith("orjson==3.13.0: PYSEC-2026-9999")
    assert lines[2].startswith("1 admitted advisories until")


def test_a_non_dict_vuln_record_is_malformed_not_dropped() -> None:
    """A record pip-audit emitted but nobody can read must fail loud, never vanish.

    RED input: ``vulns`` carries a bare string beside clean dicts. Mutant: filtering
    non-dicts out of the list reads the closure CLEAN while an advisory went unseen.
    """
    report = json.dumps(
        {"dependencies": [{"name": "orjson", "version": "3.13.0", "vulns": ["PYSEC-2026-4403"]}]}
    )
    marker, lines = verdict({"orjson": "3.13.0"}, [("orjson", "3.13.0", "")], report)
    assert marker == FEED_UNAVAILABLE
    assert "missing or malformed" in lines[0]


def _write_export(path: pathlib.Path, *lines: str) -> pathlib.Path:
    """A frozen export is hashed; the hash is what separates it from a hand-written list."""
    path.write_text("\n".join(f"{line} --hash=sha256:0" for line in lines) + "\n", encoding="utf-8")
    return path


def test_the_clean_verdict_exits_zero_and_a_hole_exits_non_zero(tmp_path: pathlib.Path) -> None:
    """The gate's exit status follows its content marker, both ways."""
    lock = tmp_path / "uv.lock"
    lock.write_text(LOCK_TEXT, encoding="utf-8")
    export = _write_export(tmp_path / "export.txt", "runtime-dep==1.0.0", "dev-only-dep==2.0.0")
    report = tmp_path / "audit.json"
    report.write_text(_report({"runtime-dep": [], "dev-only-dep": []}), encoding="utf-8")
    assert main(["audit", "--lock", str(lock), "--export", str(export), "--report", str(report)]) == 0
    _write_export(export, "runtime-dep==1.0.0")
    assert main(["audit", "--lock", str(lock), "--export", str(export), "--report", str(report)]) == 1


def test_a_hashless_export_is_refused_as_input_not_blamed_on_the_feed(
    tmp_path: pathlib.Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """A hand-written list is bad input; a dead feed is a different failure with its own marker.

    Mutant: dropping the hash check reads a hand-written closure as a real audit.
    """
    lock = tmp_path / "uv.lock"
    lock.write_text(LOCK_TEXT, encoding="utf-8")
    export = tmp_path / "export.txt"
    export.write_text("runtime-dep==1.0.0\ndev-only-dep==2.0.0\n", encoding="utf-8")
    report = tmp_path / "audit.json"
    report.write_text(_report({"runtime-dep": [], "dev-only-dep": []}), encoding="utf-8")
    assert main(["audit", "--lock", str(lock), "--export", str(export), "--report", str(report)]) == 1
    printed = capsys.readouterr().out
    assert INPUT_REFUSED in printed
    assert FEED_UNAVAILABLE not in printed, "a refused input must not borrow the feed's verdict"
    assert _write_export(export, "runtime-dep==1.0.0", "dev-only-dep==2.0.0")
    assert unhashed(read_file_text(export)) == []


def test_an_unpinned_line_is_refused_as_input_not_a_crash(
    tmp_path: pathlib.Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """An unpinned line would be silently skipped, so the gate names it and exits 1."""
    lock = tmp_path / "uv.lock"
    lock.write_text(LOCK_TEXT, encoding="utf-8")
    export = tmp_path / "export.txt"
    export.write_text("runtime-dep==1.0.0 --hash=sha256:0\ndev-only-dep\n", encoding="utf-8")
    report = tmp_path / "audit.json"
    report.write_text(_report({"runtime-dep": []}), encoding="utf-8")
    assert main(["audit", "--lock", str(lock), "--export", str(export), "--report", str(report)]) == 1
    assert "unpinned requirement" in capsys.readouterr().out


def test_a_workspace_project_is_not_a_dependency_to_audit() -> None:
    """Editable and virtual lock entries are the workspace itself, never audited."""
    assert locked_distributions(LOCK_TEXT) == {"runtime-dep": "1.0.0", "dev-only-dep": "2.0.0"}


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


def test_the_continuation_line_carries_the_hash_for_the_whole_requirement() -> None:
    """A joined continuation is one logical line, so its hash is what makes it frozen."""
    text = "runtime-dep==1.0.0 \\\n    --hash=sha256:abc\nother-dep==2.0.0\n"
    assert unhashed(text) == ["other-dep==2.0.0"]


def _audit_job() -> dict[str, object]:
    document = yaml.safe_load(read_file_text(WORKFLOW_PATH))
    assert isinstance(document, dict), "ci.yml is not a workflow"
    jobs = document.get("jobs")
    assert isinstance(jobs, dict), "ci.yml declares no jobs"
    job = jobs.get("audit")
    assert isinstance(job, dict), "ci.yml declares no audit job"
    return job


def _executable_lines(job: Mapping[str, object]) -> list[str]:
    """A job's executable lines; a comment can name a flag without running it."""
    steps = job.get("steps")
    assert isinstance(steps, list), "the audit job declares no steps"
    lines = [
        line
        for step in steps
        if isinstance(step, dict) and "run" in step
        for line in str(step["run"]).splitlines()
        if not line.strip().startswith("#")
    ]
    assert lines, "the audit job runs nothing"
    return lines


def _audit_script() -> str:
    return "\n".join(_executable_lines(_audit_job()))


def test_a_comment_cannot_satisfy_a_flag_assertion() -> None:
    """The flag reader must see executable lines only, so a comment stays quiet."""
    job = {"steps": [{"run": "# --no-hashes\necho frozen\n"}]}
    assert _executable_lines(job) == ["echo frozen"]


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


def test_the_export_is_frozen_hashed_and_strict() -> None:
    """A frozen, hashed export is the closure the lock resolves; a live or hashless one is not.

    Mutant: appending ``--no-hashes`` to the export line reds this with the hashed export
    broken, while a comment merely naming the flag stays quiet (see the comment test above).
    """
    script = _audit_script()
    export_lines = [line for line in script.splitlines() if "uv export" in line]
    assert export_lines, "the audit job must export the lock"
    assert all("--frozen" in line for line in export_lines), "--frozen: never re-resolve the lock"
    assert not any("--no-hashes" in line for line in export_lines), "the export must carry hashes"
    pip_audit_lines = [line for line in script.splitlines() if "pip-audit" in line]
    assert any("--strict" in line for line in pip_audit_lines), "--strict: fail on any finding"


def test_the_report_judged_is_the_report_pip_audit_wrote() -> None:
    """If the two paths differ the gate reads nothing and reds feed-unavailable every run."""
    script = _audit_script()
    written = _REPORT_FLAG.findall(script)
    judged = _REPORT_ARGUMENT.findall(script)
    assert written and judged, f"no report path found in the audit script: {script!r}"
    assert written == judged, f"pip-audit writes {written}, the gate judges {judged}"


def test_the_audit_job_leaves_no_pip_only_knob() -> None:
    """Pip is never asked to install anything, so a pip-only knob silently does nothing.

    Mutant: re-adding the ``PIP_ONLY_BINARY`` env key reds this.
    """
    job = _audit_job()
    assert "PIP_ONLY_BINARY" not in str(job), "an inert pip knob must not survive in the job"
    assert "--only-binary" not in _audit_script()


def test_every_declared_extra_distribution_is_in_the_lock() -> None:
    """An extra the lock never resolved is an extra the audit cannot ever see."""
    manifest = tomllib.loads(read_file_text(MANIFEST_PATH))
    extras = manifest["project"]["optional-dependencies"]
    locked = locked_distributions(read_file_text(LOCK_PATH))
    declared = {
        requirement.split("==")[0].split(">=")[0].split("[")[0].strip().lower()
        for requirements in extras.values()
        for requirement in requirements
    }
    assert not (declared - set(locked)), f"declared but not locked: {sorted(declared - set(locked))}"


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
    """Pip resolution can rewrite the closure the lock pins, so the report would describe it.

    Mutant: removing ``--disable-pip`` makes pip-audit resolve through pip instead of the export.
    """
    script = _audit_script()
    pip_audit_lines = [line for line in script.splitlines() if "pip-audit" in line]
    assert pip_audit_lines, "the audit job must run pip-audit"
    assert any("--disable-pip" in line for line in pip_audit_lines), (
        "the hashed whole-lock export must be audited without pip resolution"
    )
