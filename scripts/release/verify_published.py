"""#2301: verify every package one release published, once every sibling leg concluded.

``Refusal`` is ``RuntimeError`` (#419 seals ``scripts/`` at zero classes), so main's
``except Refusal`` also catches any ``RuntimeError`` below it: a named exposure, exit 2.
"""

from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
import tempfile
import time
from datetime import UTC, datetime
from pathlib import Path

from scripts.release._common import _run, commit_at, released
from utils.paths import REPO_ROOT, member_import_names

EXIT_OK = 0  # every published package resolved, installed and imported
EXIT_USAGE = 2  # the verifier could not judge the roster from its inputs
EXIT_MISSING = 3  # the roster's own leg never delivered the package to the index
EXIT_PENDING = 4  # a leg outlived the whole wait and still has not concluded
EXIT_IMPORT = 5  # a package installed but its import raised
EXIT_INSTALL = 6  # the published set exists on the index but would not install
EXIT_STALLED = 7  # a leg sat queued with no runner past the point a leg could take
EXIT_PROPAGATION = 8  # the leg published it and the index still has not offered it

OK_MARKER = "ok"  # one verdict word per code, so no failure can be read as another
MISSING_MARKER = "missing-from-index"
PENDING_MARKER = "still-pending"
STALLED_MARKER = "stalled"
PROPAGATION_MARKER = "propagation"
IMPORT_MARKER = "import-broken"
INSTALL_MARKER = "install-failed"
REFUSED_MARKER = "refused"

#: The one verdict table, (exit code, marker): docs/RELEASE.md documents every row, and the
#: symmetry row in tests/release/test_verify_published.py pins it to the codes and markers.
VERDICTS: tuple[tuple[int, str], ...] = (
    (EXIT_OK, OK_MARKER),
    (EXIT_USAGE, REFUSED_MARKER),
    (EXIT_MISSING, MISSING_MARKER),
    (EXIT_PENDING, PENDING_MARKER),
    (EXIT_IMPORT, IMPORT_MARKER),
    (EXIT_INSTALL, INSTALL_MARKER),
    (EXIT_STALLED, STALLED_MARKER),
    (EXIT_PROPAGATION, PROPAGATION_MARKER),
)

#: Every state the one classifier returns, one word each: docs/RELEASE.md names every row, and
#: tests/invariants/test_doc_release_claims.py iterates this table in both directions.
LEG_STATES: tuple[str, ...] = (
    "done",
    "running",
    "approval",
    "young",
    "stalled",
    "unreadable-stamp",
    "unreadable-jobs",
    "unknown-status",
)

#: The words an exit-4 pending line can print: every leg state but done and the stall.
PENDING_REASONS = tuple(word for word in LEG_STATES if word not in {"done", "stalled"})

#: The exit-3 clause for a tag with no release.yml run at all: the runbook quotes this sentence.
NEVER_DISPATCHED = "the tag was never dispatched"

RELEASE_WORKFLOW_PATH = ".github/workflows/release.yml"  # the one workflow whose runs publish
INDEX_ATTEMPTS = 6  # index probes for the whole published set before any spec is missing
INDEX_PAUSE_SECONDS = 10  # between probes; this budget models propagation, never a queue
STALL_THRESHOLD_MINUTES = 45  # a leg gets its 45 minutes; the next one with no runner is the stall
#: Every status the API reports while a leg is unfinished; a completed run is the only finished one.
PENDING_RUN_STATUSES = frozenset({"queued", "in_progress", "waiting", "requested", "pending"})

LEG_WAIT_SECONDS = 60  # between roster re-reads while a sibling leg is still running
LEG_WAIT_MINUTES = STALL_THRESHOLD_MINUTES + 1  # one past the threshold, so a leg born at t=0 stalls too
#: A read at the start and one per minute after it, so the last read lands on LEG_WAIT_MINUTES.
LEG_WAIT_READS = LEG_WAIT_MINUTES + 1

#: One normalized API record, one roster package, and one verdict: scripts/ is sealed at
#: zero classes (#419), so these stay plain maps and tuples rather than defined types.
Run = dict[str, str]
Job = dict[str, str]
Package = dict[str, str]
#: One classified leg: its run, its jobs, the classifier's state word and the age that decided it.
Leg = tuple[Run, tuple[Job, ...], str, float | None]
Verdict = tuple[int, tuple[str, ...]]
#: The one refusal type: scripts/ is sealed at zero classes (#419), so nothing new is defined.
Refusal = RuntimeError


def spec_of(package: Package) -> str:
    """The exact requirement this verifier installs: the name pinning the version."""
    return f"{package['name']}=={package['version']}"


def _execute(command: list[str]) -> subprocess.CompletedProcess[str]:
    """The one subprocess door; tests replace it and never run a command."""
    return _run(command, capture=True)


def _pause(seconds: float) -> None:
    """The one wait; tests replace it, so no row ever sleeps."""
    time.sleep(seconds)


def _now() -> datetime:
    """The one clock; tests replace it, so no row depends on the wall time."""
    return datetime.now(UTC)


def _environment(name: str) -> str:
    """One required variable: an absent one is a refusal, never a bare exit from a helper."""
    value = os.environ.get(name, "")
    if not value:
        raise Refusal(f"{name} is not set, so the verifier cannot name what it must judge")
    return value


def _first_error(result: subprocess.CompletedProcess[str]) -> str:
    """The report line a reader acts on: pip's ERROR line, else the interpreter's last line."""
    lines = [line.strip() for line in (result.stderr or result.stdout or "").splitlines() if line.strip()]
    named = [line for line in lines if line.startswith("ERROR")]
    if named:
        return named[0]
    return lines[-1] if lines else f"exit {result.returncode} with no report"


def _reply(payload: object, field: str) -> list[dict[str, object]]:
    """The record list a reply carries, refusing a reply whose shape says nothing."""
    entries = payload.get(field) if isinstance(payload, dict) else payload
    if not isinstance(entries, list):
        raise Refusal(f"the Actions reply carries no {field} list")
    return [entry for entry in entries if isinstance(entry, dict)]


def _is_release_run(entry: dict[str, object]) -> bool:
    """A run belongs here only when its record names release.yml's path, exactly."""
    path = str(entry.get("path") or "")
    if not path:
        raise Refusal("an Actions run record carries no path, so nothing names the workflow it ran")
    return path == RELEASE_WORKFLOW_PATH


def parse_runs(payload: object) -> tuple[Run, ...]:
    """Every release.yml run in one reply; an absent field is recorded, never guessed."""
    runs = tuple(
        {
            "id": str(entry.get("id") or 0),
            "tag": str(entry.get("head_branch") or ""),
            "status": str(entry.get("status") or "unknown"),
            "conclusion": str(entry.get("conclusion") or ""),
            "created_at": str(entry.get("created_at") or ""),
            "url": str(entry.get("html_url") or ""),
        }
        for entry in _reply(payload, "workflow_runs")
        if _is_release_run(entry)
    )
    if not runs:
        raise Refusal("the Actions reply names no release.yml run at this commit")
    return runs


def parse_jobs(payload: object) -> tuple[Job, ...]:
    """Every job a run record names, with the runner each one holds or lacks."""
    return tuple(
        {
            "name": str(entry.get("name") or ""),
            "status": str(entry.get("status") or "unknown"),
            "runner_name": str(entry.get("runner_name") or ""),
        }
        for entry in _reply(payload, "jobs")
    )


def pending_runs(runs: tuple[Run, ...]) -> tuple[Run, ...]:
    """The runs that have not concluded; an unreadable state counts as pending."""
    return tuple(run for run in runs if run["status"] != "completed")


def owning_run(tag: str, runs: tuple[Run, ...]) -> Run | None:
    """The newest run that published ``tag``: a re-run outranks the failed original it repeats."""
    matching = [run for run in runs if run["tag"] == tag]
    return max(matching, key=_newest_first) if matching else None


def released_packages(root: Path = REPO_ROOT, *, at: str = "HEAD") -> tuple[Package, ...]:
    """The roster entries tagged at ``at`` (a commit id or HEAD), components first, umbrella last."""
    entries = released(root, at=at)
    if not entries:
        raise Refusal(f"no roster tag points at {at} under {root}")
    ordered = sorted(entries, key=lambda entry: entry["path"] == ".")
    return tuple(
        {"name": entry["name"], "version": entry["version"], "tag": entry["tag"]} for entry in ordered
    )


def _created_at(created_at: str) -> datetime | None:
    """The record's own instant, or None when it carries no usable stamp."""
    try:
        created = datetime.fromisoformat(created_at.replace("Z", "+00:00"))
    except ValueError:
        return None
    return created if created.tzinfo else created.replace(tzinfo=UTC)


def _age_minutes(created_at: str, now: datetime) -> float | None:
    """Minutes since a run was created, or None when the record has no usable stamp."""
    created = _created_at(created_at)
    return None if created is None else (now - created).total_seconds() / 60


def _newest_first(run: Run) -> datetime:
    """The run's own instant as a sort key: ordered by time, never by how its text happens to sort."""
    return _created_at(run["created_at"]) or datetime.min.replace(tzinfo=UTC)


def _serving_jobs(jobs: tuple[Job, ...]) -> tuple[str, ...]:
    """The jobs a runner executes or is assigned to; a waiting job awaits a person."""
    return tuple(job["name"] for job in jobs if job["runner_name"] or job["status"] == "in_progress")


def _holds_a_runner(jobs: tuple[Job, ...]) -> bool:
    """Whether any job in the leg holds a runner."""
    return bool(_serving_jobs(jobs))


def approval_blocked(jobs: tuple[Job, ...]) -> tuple[str, ...]:
    """The jobs that await an environment approval: no runner can ever take them."""
    return tuple(job["name"] for job in jobs if job["status"] == "waiting")


def stalled_line(run: Run, jobs: tuple[Job, ...], age: float) -> str:
    """The stall verdict: the leg is past any queue, and nothing in it holds a runner."""
    published = run["tag"] or "a release.yml run"
    queued = ", ".join(job["name"] for job in jobs if job["status"] == "queued") or "every job"
    return f"{STALLED_MARKER}: {published} queued with no runner for {int(age)} minutes ({queued})"


def _leg_state_and_age(run: Run, jobs: tuple[Job, ...], now: datetime) -> tuple[str, float | None]:
    """The one classifier: a ``LEG_STATES`` word for this leg, and the age that decided it."""
    age = _age_minutes(run["created_at"], now)
    if run["status"] == "completed":
        return "done", age
    if run["status"] not in PENDING_RUN_STATUSES:
        return "unknown-status", age
    if age is None:
        return "unreadable-stamp", age
    if not jobs:
        return "unreadable-jobs", age
    if approval_blocked(jobs):
        return "approval", age
    if _holds_a_runner(jobs):
        return "running", age
    if age > STALL_THRESHOLD_MINUTES:
        return "stalled", age
    return "young", age


def leg_state(run: Run, jobs: tuple[Job, ...], now: datetime) -> str:
    """The one state this leg is in: every line the verifier prints reads it, never a copy."""
    return _leg_state_and_age(run, jobs, now)[0]


def _jobs_for(run: Run) -> tuple[Job, ...]:
    """The run's jobs: read for a leg that has not concluded, because a done leg queues nothing."""
    if run["status"] not in PENDING_RUN_STATUSES:
        return ()
    return parse_jobs(_fetch_jobs(int(run["id"] or 0)))


def _legs(runs: tuple[Run, ...], now: datetime) -> tuple[Leg, ...]:
    """Every run with the jobs read for it, the state the one classifier gave it and its age."""
    return tuple(
        (run, jobs, *_leg_state_and_age(run, jobs, now)) for run in runs for jobs in (_jobs_for(run),)
    )


def stalled_lines(legs: tuple[Leg, ...]) -> tuple[str, ...]:
    """One line per leg the one classifier calls stalled, with the age that decided it."""
    return tuple(
        stalled_line(run, jobs, age)
        for run, jobs, state, age in legs
        if state == "stalled" and age is not None
    )


def probe_command(pip: str, specs: tuple[str, ...]) -> list[str]:
    """The index probe: resolve these exact specs and their absence, install nothing."""
    return [pip, "install", "--quiet", "--dry-run", "--no-deps", *specs]


def missing_specs(pip: str, specs: tuple[str, ...]) -> tuple[str, ...]:
    """The specs the index never offers, judged only after the whole probe window."""
    for attempt in range(1, INDEX_ATTEMPTS + 1):
        if attempt > 1:
            _pause(INDEX_PAUSE_SECONDS)
        if _execute(probe_command(pip, specs)).returncode == 0:
            return ()
        print(f"::notice::{PROPAGATION_MARKER}: the published set is not offered yet, probe {attempt}")
    return tuple(spec for spec in specs if _execute(probe_command(pip, (spec,))).returncode != 0)


def absence_verdict(packages: tuple[Package, ...], specs: tuple[str, ...], runs: tuple[Run, ...]) -> Verdict:
    """Split an absent package by its owning leg: never published, or published and lagging."""
    missing: list[str] = []
    lagging: list[str] = []
    for spec in specs:
        package = _package(packages, spec)
        run = owning_run(package["tag"], runs)
        if run and run["conclusion"] == "success":
            published = f"{PROPAGATION_MARKER}: index has not offered {spec_of(package)} yet"
            lagging.append(f"{published} ({_owner(run)})")
        else:
            missing.append(f"{MISSING_MARKER}: {spec_of(package)} ({_owner(run)}, {_why(run)})")
    return (EXIT_MISSING if missing else EXIT_PROPAGATION, tuple(missing + lagging))


def _owner(run: Run | None) -> str:
    """The owning run as one clause a verdict line can carry."""
    return f"tag {run['tag']}, run {run['url']}" if run else "no release.yml run at this commit"


def _why(run: Run | None) -> str:
    """Why nothing reached the index: a failed leg, an unstarted tag, or an unreadable one."""
    if run is None:
        return NEVER_DISPATCHED
    return f"its leg concluded {run['conclusion'] or 'nothing'}"


def _pending_clause(run: Run, jobs: tuple[Job, ...], state: str) -> str:
    """The fact behind one pending state, in the words a reader acts on."""
    if state == "approval":
        return f"awaiting environment approval for {', '.join(approval_blocked(jobs))}"
    if state == "running":
        return f"a runner is assigned to {', '.join(_serving_jobs(jobs))}"
    if state == "young":
        return f"inside its first {STALL_THRESHOLD_MINUTES} minutes, so no runner is late yet"
    if state == "unreadable-stamp":
        return "its created_at cannot be read, so its age is unknown"
    if state == "unreadable-jobs":
        return "the job list is empty, so no queue can be read from it"
    if state == "unknown-status":
        return f"a status this verifier does not know: {run['status']}"
    raise Refusal(f"leg state {state!r} has no pending reason line")


def _pending_line(run: Run, jobs: tuple[Job, ...], state: str) -> str:
    """One unconcluded run: its tag, its own state, its url, and the fact behind that state."""
    tag = run["tag"] or "a release.yml run"
    where = f" at {run['url']}" if run["url"] else ""
    return f"{tag} is {run['status']}{where}, {_pending_clause(run, jobs, state)}"


def pending_lines(legs: tuple[Leg, ...]) -> tuple[str, ...]:
    """One line per unconcluded run, each naming its own state word from the one classifier."""
    return tuple(
        f"{PENDING_MARKER}: {state}: {_pending_line(run, jobs, state)}"
        for run, jobs, state, _age in legs
        if state in PENDING_REASONS
    )


def wait_for_legs(head_sha: str, runs: tuple[Run, ...]) -> tuple[tuple[Run, ...], Verdict | None]:
    """Re-read the roster's legs until each concludes; every read asks the stall question first."""
    legs: tuple[Leg, ...] = ()
    for read in range(LEG_WAIT_READS):
        now = _now()
        legs = _legs(runs, now)
        stalled = stalled_lines(legs)
        if stalled:
            return runs, (EXIT_STALLED, stalled)
        waiting = pending_runs(runs)
        if not waiting:
            return runs, None
        if read + 1 < LEG_WAIT_READS:
            _pause(LEG_WAIT_SECONDS)
            runs = parse_runs(_fetch_runs(head_sha))
    return runs, (EXIT_PENDING, pending_lines(legs))


def _create_venv(directory: Path) -> tuple[str, str]:
    """A throwaway environment's pip and interpreter, refusing when it cannot be made."""
    created = _execute([sys.executable, "-m", "venv", str(directory)])
    if created.returncode != 0:
        raise Refusal(f"the throwaway venv could not be created: {_first_error(created)}")
    return str(directory / "bin" / "pip"), str(directory / "bin" / "python")


def install_command(pip: str, specs: tuple[str, ...]) -> list[str]:
    """Install the whole published set, with dependencies, into the one environment."""
    return [pip, "install", "--quiet", *specs]


def import_names(root: Path = REPO_ROOT) -> tuple[str, ...]:
    """Every import name the roster ships, from each member's own wheel manifest."""
    try:
        return member_import_names(root)
    except AssertionError as error:
        raise Refusal(f"the roster at {root} ships no importable package: {error}") from error


def broken_imports(python: str, names: tuple[str, ...]) -> tuple[str, ...]:
    """One line per import that raised, naming the error rather than the exit code."""
    broken: list[str] = []
    for name in names:
        if not name.isidentifier():
            raise Refusal(f"derived import name {name!r} is not a module name")
        result = _execute([python, "-c", f"import {name}"])
        if result.returncode != 0:
            broken.append(f"{IMPORT_MARKER}: {name}: {_first_error(result)}")
    return tuple(broken)


def verdict(root: Path = REPO_ROOT) -> Verdict:
    """Wait for every sibling leg, then gate on presence, one install, then every import."""
    head_sha = _environment("HEAD_SHA")
    packages = released_packages(root, at=commit_at(head_sha, root))
    runs, early = wait_for_legs(head_sha, parse_runs(_fetch_runs(head_sha)))
    if early is not None:
        return early

    directory = Path(tempfile.mkdtemp(prefix="crawlutron-verify-"))
    try:
        pip, python = _create_venv(directory)
        missing = missing_specs(pip, tuple(spec_of(package) for package in packages))
        if missing:
            return absence_verdict(packages, missing, runs)

        install = _execute(install_command(pip, tuple(spec_of(package) for package in packages)))
        if install.returncode != 0:
            return (EXIT_INSTALL, (f"{INSTALL_MARKER}: {_first_error(install)}",))

        broken = broken_imports(python, import_names(root))
        if broken:
            return (EXIT_IMPORT, broken)
    finally:
        shutil.rmtree(directory, ignore_errors=True)
    return (EXIT_OK, tuple(f"{OK_MARKER}: {spec_of(package)}" for package in packages))


def _package(packages: tuple[Package, ...], spec: str) -> Package:
    """The package a missing spec came from; the probe only ever reports our specs."""
    return next(package for package in packages if spec_of(package) == spec)


def _fetch_runs(head_sha: str) -> object:
    """Every Actions run at one commit, read through the one ``gh api`` door."""
    repository = _environment("GITHUB_REPOSITORY")
    return _get(f"repos/{repository}/actions/runs?head_sha={head_sha}&per_page=100")


def _fetch_jobs(run_id: int) -> object:
    """Every job in one run: the only place a runner-less or approval-blocked job is visible."""
    if not run_id:
        raise Refusal("a run record carries no id, so its jobs cannot be read")
    repository = _environment("GITHUB_REPOSITORY")
    return _get(f"repos/{repository}/actions/runs/{run_id}/jobs?per_page=100")


def _get(path: str) -> object:
    """One read against the Actions API; a refusal here is a refusal, not a verdict."""
    result = _execute(["gh", "api", path])
    if result.returncode != 0:
        raise Refusal(f"the Actions reply for {path} could not be read: {_first_error(result)}")
    try:
        return json.loads(result.stdout or "")
    except json.JSONDecodeError as error:
        raise Refusal(f"the Actions reply for {path} is not JSON: {error}") from error


def _annotation(code: int, line: str) -> str:
    """A GitHub annotation earns its own line; a pass is noted rather than hidden."""
    if code == EXIT_OK:
        return f"::notice::{line}"
    if code in {EXIT_PENDING, EXIT_PROPAGATION}:
        return f"::warning::{line}"
    return f"::error::{line}"


def main() -> int:
    """Print one line per package or per refusal, then exit with its own code."""
    try:
        code, lines = verdict()
    except Refusal as refusal:
        print(f"{REFUSED_MARKER}: {refusal}", file=sys.stderr)
        return EXIT_USAGE

    for line in lines:
        print(_annotation(code, line))
    return code


if __name__ == "__main__":
    sys.exit(main())
