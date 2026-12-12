"""The verdict behind a gate job's conclusion, with its junit evidence read.

A cancelled conclusion is all ``needs`` carries, so a job that passed before an
incident can read as never-ran; the artifact it uploaded says which case it was.
"""

from __future__ import annotations

import argparse
import sys
from collections.abc import Iterable, Mapping, MutableMapping, Sequence
from pathlib import Path
from typing import Literal

from lxml import etree

from scripts.junit_xml import parsed, testcases
from scripts.walk_primitives import files_on_disk

SUCCESS = "success"
#: Conclusions that say nothing about whether the job's work happened.
UNSETTLED = frozenset({"cancelled", "skipped"})
#: Artifact name prefix -> the gate job that uploads it.
ARTIFACT_JOBS = (
    ("junit-results-", "battery"),
    ("junit-real-pbkdf2", "real-pbkdf2"),
    ("junit-test-browser", "test-browser"),
)

#: One distinguishable outcome; only ``passed`` is green.
Verdict = Literal["passed", "failed", "never-ran", "cancelled-after-success", "cancelled-after-failure"]
PASSED: Verdict = "passed"
FAILED: Verdict = "failed"
NEVER_RAN: Verdict = "never-ran"
CANCELLED_AFTER_SUCCESS: Verdict = "cancelled-after-success"
CANCELLED_AFTER_FAILURE: Verdict = "cancelled-after-failure"

#: Junit totals over one job's artifacts, merged across files.
Evidence = Mapping[str, int]
_TOTALS = ("tests", "failures", "errors", "skipped")


def _evidence(tests: int = 0, failures: int = 0, errors: int = 0, skipped: int = 0) -> dict[str, int]:
    """One evidence record; a name with no count stays zero."""
    return {"tests": tests, "failures": failures, "errors": errors, "skipped": skipped}


def _passed(evidence: Evidence) -> int:
    """Cases that ran and passed: everything counted that did not fail, error or skip."""
    return evidence["tests"] - evidence["failures"] - evidence["errors"] - evidence["skipped"]


def _merged(left: Evidence, right: Evidence) -> dict[str, int]:
    return {name: left[name] + right[name] for name in _TOTALS}


def _case_evidence(case: etree._Element) -> dict[str, int]:
    """One testcase counted by its strongest child: failure, error, skipped, pass."""
    if case.find("failure") is not None:
        return _evidence(tests=1, failures=1)
    if case.find("error") is not None:
        return _evidence(tests=1, errors=1)
    if case.find("skipped") is not None:
        return _evidence(tests=1, skipped=1)
    return _evidence(tests=1)


def read_evidence(directory: Path) -> dict[str, int] | None:
    """The junit totals under one artifact directory, or None when it holds no XML."""
    files = files_on_disk(directory, "*.xml") if directory.is_dir() else ()
    if not files:
        return None
    totals: MutableMapping[str, int] = _evidence()
    for path in files:
        for case in testcases(parsed(path)):
            totals = _merged(totals, _case_evidence(case))
    return dict(totals)


def evidence_directories(root: Path, job: str) -> list[Path]:
    """Every downloaded artifact directory under ``root`` that belongs to ``job``."""
    prefixes = tuple(prefix for prefix, owner in ARTIFACT_JOBS if owner == job)
    if not prefixes or not root.is_dir():
        return []
    # Derived from the reports themselves: a directory with no XML is no evidence.
    names = {path.relative_to(root).parts[0] for path in files_on_disk(root, "**/*.xml")}
    return sorted(root / name for name in names if name.startswith(prefixes) and (root / name).is_dir())


def classify(conclusion: str, evidence: Evidence | None) -> Verdict:
    """The verdict for one job: the conclusion, checked against the artifact.

    ``skipped`` never ran; ``cancelled`` may have passed first, and a partial
    artifact is named rather than trusted, so a green one is never upgraded.
    """
    if conclusion == SUCCESS:
        return PASSED
    if conclusion not in UNSETTLED:
        return FAILED
    if conclusion == "skipped" or evidence is None:
        return NEVER_RAN
    if evidence["failures"] or evidence["errors"]:
        return CANCELLED_AFTER_FAILURE
    if _passed(evidence) > 0:
        return CANCELLED_AFTER_SUCCESS
    return NEVER_RAN


def _tally(evidence: Evidence) -> str:
    return (
        f"{_passed(evidence)} passed, {evidence['failures']} failed, "
        f"{evidence['errors']} errored, {evidence['skipped']} skipped"
    )


def message(job: str, conclusion: str, verdict: Verdict, evidence: Evidence | None) -> str | None:
    """The line a reader needs, or None when the job passed."""
    if verdict == PASSED:
        return None
    if verdict == FAILED:
        return f"{job}: concluded {conclusion} - it ran and failed; the job log names the step"
    recorded = f"its junit records {_tally(evidence)}" if evidence is not None else "no junit evidence"
    if verdict == CANCELLED_AFTER_FAILURE:
        return f"{job}: concluded {conclusion} but {recorded} - it ran and failed before the cancellation"
    if verdict == CANCELLED_AFTER_SUCCESS:
        return (
            f"{job}: concluded {conclusion} but {recorded} - the work had finished; the conclusion is "
            "an incident mislabel, not a diff failure. Re-run the job; a partial run also writes a "
            f"green junit, so never treat {conclusion} as evidence about the diff"
        )
    return f"{job}: concluded {conclusion} with {recorded} - killed or never executed"


def _parse_job(value: str) -> tuple[str, str]:
    name, separator, conclusion = value.partition("=")
    if not separator or not name or not conclusion:
        raise argparse.ArgumentTypeError(f"expected NAME=CONCLUSION, got {value!r}")
    return name, conclusion


def _parse_path(value: str) -> tuple[str, Path]:
    name, separator, directory = value.partition("=")
    if not separator or not name or not directory:
        raise argparse.ArgumentTypeError(f"expected NAME=DIR, got {value!r}")
    return name, Path(directory)


def verdicts(
    jobs: Iterable[tuple[str, str]], evidence: Mapping[str, Sequence[Path]]
) -> list[tuple[str, str, Verdict, Evidence | None]]:
    """One verdict per job, its evidence merged over every directory named for it."""
    found: list[tuple[str, str, Verdict, Evidence | None]] = []
    for name, conclusion in jobs:
        merged: Evidence | None = None
        for directory in evidence.get(name, ()):
            part = read_evidence(directory)
            if part is not None:
                merged = part if merged is None else _merged(merged, part)
        found.append((name, conclusion, classify(conclusion, merged), merged))
    return found


def evidence_for(
    jobs: Iterable[tuple[str, str]], root: Path, named: Iterable[tuple[str, Path]]
) -> dict[str, list[Path]]:
    """Job -> evidence directories: artifact-prefix matches under ``root``, plus named ones."""
    evidence: dict[str, list[Path]] = {name: evidence_directories(root, name) for name, _ in jobs}
    for name, directory in named:
        evidence.setdefault(name, []).append(directory)
    return evidence


def main(argv: Sequence[str] | None = None) -> int:
    """Print one line per non-success; exit 1 unless every job passed.

    ``--record`` is the workflow's form: it prints ``verdicts=`` and exits 0,
    because the aggregate gate owns the red and this step only names evidence.
    """
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0] if __doc__ else "")
    parser.add_argument("--job", action="append", type=_parse_job, default=[], metavar="NAME=CONCLUSION")
    parser.add_argument("--evidence-root", type=Path, default=Path("junit-evidence"))
    parser.add_argument("--evidence", action="append", type=_parse_path, default=[], metavar="NAME=DIR")
    parser.add_argument("--record", action="store_true", help="print verdicts= for a step output; never red")
    args = parser.parse_args(argv)
    try:
        rows = verdicts(args.job, evidence_for(args.job, args.evidence_root, args.evidence))
    except (OSError, etree.XMLSyntaxError) as problem:
        if args.record:
            print(f"verdicts=unreadable junit evidence: {problem}")
            return 0
        print(f"job verdicts: unreadable junit evidence: {problem}", file=sys.stderr)
        return 1
    lines = [
        line
        for name, conclusion, verdict, evidence in rows
        if (line := message(name, conclusion, verdict, evidence))
    ]
    if args.record:
        print(f"verdicts={' | '.join(lines)}")
        return 0
    for line in lines:
        print(line)
    return 1 if any(verdict != PASSED for _name, _conclusion, verdict, _evidence in rows) else 0


if __name__ == "__main__":
    raise SystemExit(main())
