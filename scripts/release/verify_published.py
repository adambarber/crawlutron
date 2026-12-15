"""#2301: verify every package one release published, once every sibling leg concluded.

The umbrella's own publish run cannot judge the roster: its dependencies publish in
sibling ``release.yml`` runs queued behind it.
"""

from __future__ import annotations

import json
import shutil
import subprocess
import sys
import tempfile
import time
from datetime import UTC, datetime
from pathlib import Path

from scripts.release._common import _require_env, _run, released
from utils.paths import REPO_ROOT, member_import_names

EXIT_OK = 0  # every published package resolved, installed and imported
EXIT_USAGE = 2  # the verifier could not judge the roster from its inputs
EXIT_MISSING = 3  # the roster's own leg never delivered the package to the index
EXIT_PENDING = 4  # a sibling release.yml run is inside its normal wait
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

RELEASE_WORKFLOW_FILE = "release.yml"  # the one workflow whose runs publish the roster
INDEX_ATTEMPTS = 6  # index probes for the whole published set before any spec is missing
INDEX_PAUSE_SECONDS = 10  # between probes; this budget models propagation, never a queue
STALL_THRESHOLD_MINUTES = 45  # a leg with no runner this long never got one: the cli leg sat 50

#: One normalized API record, one roster package, and one verdict: scripts/ is sealed at
#: zero classes (#419), so these stay plain maps and tuples rather than defined types.
Run = dict[str, str]
Job = dict[str, str]
Package = dict[str, str]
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


def _first_error(result: subprocess.CompletedProcess[str]) -> str:
    """The report line a reader acts on: pip's ERROR line when there is one."""
    lines = [line.strip() for line in (result.stderr or result.stdout or "").splitlines() if line.strip()]
    named = [line for line in lines if line.startswith("ERROR")]
    return named[0] if named else next(iter(lines), f"exit {result.returncode} with no report")


def _reply(payload: object, field: str) -> list[dict[str, object]]:
    """The record list a reply carries, refusing a reply whose shape says nothing."""
    entries = payload.get(field) if isinstance(payload, dict) else payload
    if not isinstance(entries, list):
        raise Refusal(f"the Actions reply carries no {field} list")
    return [entry for entry in entries if isinstance(entry, dict)]


def _is_release_run(entry: dict[str, object]) -> bool:
    """A run belongs here when it is release.yml's, or when the reply is already scoped."""
    path = str(entry.get("path") or "")
    return not path or path.endswith(RELEASE_WORKFLOW_FILE)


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
    """The release.yml run that published ``tag``, when one names it."""
    return next((run for run in runs if run["tag"] == tag), None)


def released_packages(root: Path = REPO_ROOT) -> tuple[Package, ...]:
    """The roster entries tagged at this checkout, components first and umbrella last."""
    entries = released(root)
    if not entries:
        raise Refusal(f"no roster tag points at this commit under {root}")
    ordered = sorted(entries, key=lambda entry: entry["path"] == ".")
    return tuple(
        {"name": entry["name"], "version": entry["version"], "tag": entry["tag"]} for entry in ordered
    )


def _age_minutes(created_at: str, now: datetime) -> float | None:
    """Minutes since a run was created, or None when the record has no usable stamp."""
    try:
        created = datetime.fromisoformat(created_at.replace("Z", "+00:00"))
    except ValueError:
        return None
    if created.tzinfo is None:
        created = created.replace(tzinfo=UTC)
    return (now - created).total_seconds() / 60


def _holds_a_runner(jobs: tuple[Job, ...]) -> bool:
    """Whether any job in the run has a runner or is being served by one."""
    return any(job["runner_name"] or job["status"] in {"in_progress", "waiting"} for job in jobs)


def stalled_line(run: Run, jobs: tuple[Job, ...], age: float) -> str:
    """The stall verdict: the leg is past any queue, and nothing in it holds a runner."""
    published = run["tag"] or "a release.yml run"
    queued = ", ".join(job["name"] for job in jobs if job["status"] == "queued") or "every job"
    return f"{STALLED_MARKER}: {published} queued with no runner for {int(age)} minutes ({queued})"


def stalled_lines(runs: tuple[Run, ...], now: datetime) -> tuple[str, ...]:
    """One line per leg past the threshold with no runner anywhere in the run."""
    lines: list[str] = []
    for run in runs:
        age = _age_minutes(run["created_at"], now)
        if run["status"] not in {"queued", "in_progress"} or age is None or age < STALL_THRESHOLD_MINUTES:
            continue
        jobs = parse_jobs(_fetch_jobs(int(run["id"] or 0)))
        if jobs and not _holds_a_runner(jobs):
            lines.append(stalled_line(run, jobs, age))
    return tuple(lines)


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
        return "the tag was never dispatched"
    return f"its leg concluded {run['conclusion'] or 'nothing'}"


def _pending_line(run: Run) -> str:
    """One unconcluded run, named by the tag it publishes and where to watch it."""
    tag = run["tag"] or "a release.yml run"
    where = f" at {run['url']}" if run["url"] else ""
    return f"{tag} is {run['status']}{where}"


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
    names = member_import_names(root)
    if not names:
        raise Refusal(f"the roster at {root} ships no importable package")
    return names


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
    """Gate on a stalled or unborn leg, then presence, then one install, then every import."""
    head_sha = _require_env("HEAD_SHA")
    packages = released_packages(root)
    runs = parse_runs(_fetch_runs(head_sha))

    stalled = stalled_lines(runs, _now())
    if stalled:
        return (EXIT_STALLED, stalled)
    waiting = pending_runs(runs)
    if waiting:
        return (EXIT_PENDING, tuple(f"{PENDING_MARKER}: {_pending_line(run)}" for run in waiting))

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
    repository = _require_env("GITHUB_REPOSITORY")
    return _get(f"repos/{repository}/actions/runs?head_sha={head_sha}&per_page=100")


def _fetch_jobs(run_id: int) -> object:
    """Every job in one run: the only place a runner-less queued job is visible."""
    if not run_id:
        raise Refusal("a run record carries no id, so its jobs cannot be read")
    repository = _require_env("GITHUB_REPOSITORY")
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
