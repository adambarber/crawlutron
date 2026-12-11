"""The battery's shard split and the duration store that weights it."""

from __future__ import annotations

import re
from pathlib import Path

import pytest

from scripts.executables import BASH, require_executable
from scripts.walk_primitives import read_file_text
from tests._subprocess_helpers import run_cmd
from tests.chokepoint_paths import REPO_ROOT
from tests.workflows._cache_keys import CACHE_ENDPOINTS
from tests.workflows._model import Job, Step, Workflow, parse_document, workflow

CI_PATH = REPO_ROOT / ".github/workflows/ci.yml"
ACTION_PATH = REPO_ROOT / ".github/actions/run-tests/action.yml"


def _document(path):
    document, _ = parse_document(path)
    assert isinstance(document, dict)
    return document


def test_the_battery_shards_use_the_order_independent_split() -> None:
    """pytest-split's default chunks the RANDOMIZED order: shards overlap and miss.

    Measured: default 12178 slots (dupes+gaps); least_duration 4x2740 disjoint, stable.
    """
    battery = _document(CI_PATH)["jobs"]["battery"]
    strategy = battery["strategy"]
    assert strategy["fail-fast"] is False
    shards = strategy["matrix"]["shard"]
    assert shards == list(range(1, len(shards) + 1)), f"shards must be 1..N with no gap: {shards}"
    door = next(step for step in battery["steps"] if "run-tests" in str(step.get("uses") or ""))
    assert door["with"]["shard"] == "${{ matrix.shard }}"
    assert door["with"]["splits"] == "${{ strategy.job-total }}"
    assert door["with"]["collect_out"] == "collected-ids.txt"


def _door_calls(
    tmp_path: Path, *, shard: str, splits: str, collect_out: str, browser: bool = False
) -> list[list[str]]:
    """Every pytest invocation the door's Run pytest step makes, from a stub that logs its argv."""
    step = next(step for step in _document(ACTION_PATH)["runs"]["steps"] if step.get("name") == "Run pytest")
    log = tmp_path / "calls.log"
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    python = tmp_path / ".venv" / "bin" / "python"
    python.parent.mkdir(parents=True)
    log_line = f'printf "ARG:%s\\n" "$@" >> "{log}"\nprintf "END\\n" >> "{log}"\n'
    python.write_text(f"#!/bin/sh\n{log_line}", encoding="utf-8")
    python.chmod(0o755)
    xvfb = bin_dir / "xvfb-run"
    xvfb.write_text('#!/bin/bash\nshift\nexec "$@"\n', encoding="utf-8")
    xvfb.chmod(0o755)
    output = tmp_path / "github-output"
    output.write_text("", encoding="utf-8")
    env = {
        "PATH": f"{bin_dir}:/bin:/usr/bin",
        "GITHUB_OUTPUT": str(output),
        "MARKER": "not (browser or slow or real_pbkdf2)",
        "BROWSER": "true" if browser else "false",
        "SHARD": shard,
        "SPLITS": splits,
        "COLLECT_OUT": collect_out,
    }
    script = str(step["run"]).replace("${{ github.job }}", "battery")
    completed = run_cmd([require_executable(BASH), "-e", "-c", script], cwd=tmp_path, env=env)
    assert completed.returncode == 0, completed.stderr
    calls: list[list[str]] = []
    current: list[str] = []
    for line in read_file_text(log).splitlines() if log.exists() else []:
        if line == "END":
            calls.append(current)
            current = []
        else:
            current.append(line.removeprefix("ARG:"))
    return calls


def _kinds(calls: list[list[str]]) -> list[str]:
    return ["collect" if "--collect-only" in call else "run" for call in calls]


@pytest.mark.parametrize("browser", [False, True])
def test_the_first_shard_collects_the_selection_before_running(tmp_path: Path, browser: bool) -> None:
    """Shard 1 collects the whole selection first, so every shard's union is known."""
    calls = _door_calls(tmp_path, shard="1", splits="4", collect_out="collected-ids.txt", browser=browser)
    assert _kinds(calls) == ["collect", "run"]
    collect = calls[0]
    assert collect[:2] == ["-m", "pytest"]
    assert collect[collect.index("--collect-only") - 1] == "not (browser or slow or real_pbkdf2)"
    assert collect[collect.index("--collect-only") + 1] == "-q"
    run = calls[1]
    assert run[run.index("--splits") + 1] == "4"
    assert run[run.index("--group") + 1] == "1"
    assert run[run.index("--splitting-algorithm") + 1] == "least_duration"


@pytest.mark.parametrize(("shard", "collect_out"), [("3", "collected-ids.txt"), ("", "")])
def test_only_the_first_shard_collects(tmp_path: Path, shard: str, collect_out: str) -> None:
    """A later shard and an unsharded run never write the inventory; shard 1 alone does."""
    calls = _door_calls(tmp_path, shard=shard, splits="4", collect_out=collect_out)
    assert calls
    assert "--collect-only" not in [token for call in calls for token in call]


def test_an_unwired_inventory_collects_nothing(tmp_path: Path) -> None:
    """With no COLLECT_OUT wired, shard 1 collects nothing: the guard is the variable."""
    calls = _door_calls(tmp_path, shard="1", splits="4", collect_out="")
    assert calls
    assert _kinds(calls) == ["run"]


# The canonical store is one immutable entry per commit; the key names that commit.
CANONICAL = "canonical-durations-"
# The commit this run builds on: a PR's base, a push's before, else the dispatched sha.
BUILDS_ON = "${{ github.event.pull_request.base.sha || github.event.before || github.sha }}"
RESTORE_KEY = CANONICAL + BUILDS_ON
SAVE_KEY = CANONICAL + "${{ github.sha }}"
_EXPRESSION = re.compile(r"\$\{\{(.*?)\}\}", re.DOTALL)
# Contexts that differ between the legs of one run; in a restore key they split it.
_PER_LEG = re.compile(r"\b(?:matrix|strategy|needs)\b")
_BATTERY_RESTORE = "Restore the canonical pytest duration store"
_DURATIONS_RESTORE = "Restore the canonical duration store"
_DURATIONS_SAVE = "Save the canonical duration store"
_RESTORE_WITH = {"path": ".test_durations", "key": RESTORE_KEY, "fail-on-cache-miss": False}


def _duration_cache_steps(ci: Workflow) -> list[tuple[Job, Step]]:
    """Every cache step that reads or writes the canonical store, found by its path."""
    return [
        (job, step)
        for job in ci.jobs.values()
        for step in job.steps
        if str(step.uses or "").startswith(CACHE_ENDPOINTS)
        and ".test_durations" in str(step.with_.get("path", ""))
    ]


def _canonical_cache_findings(ci: Workflow) -> list[str]:
    """Every way one run's legs can restore different stores, or a miss can turn loud."""
    findings: list[str] = []
    restores: list[str] = []
    saves: list[str] = []
    for job, step in _duration_cache_steps(ci):
        key = str(step.with_.get("key", ""))
        uses = str(step.uses or "")
        where = f"{job.key}:{step.name}"
        for body in _EXPRESSION.findall(key):
            per_leg = _PER_LEG.search(body)
            if per_leg:
                findings.append(f"{where}: cache key reads per-leg {per_leg.group()!r}: {key}")
        if "cache/restore@" in uses:
            restores.append(key)
            if "restore-keys" in step.with_:
                findings.append(
                    f"{where}: prefix fallback may resolve a different entry per leg: "
                    f"{step.with_['restore-keys']!r}"
                )
            if step.with_.get("fail-on-cache-miss") is not False:
                findings.append(
                    f"{where}: a cache miss must stay quiet, fail-on-cache-miss is "
                    f"{step.with_.get('fail-on-cache-miss')!r}"
                )
            if key != RESTORE_KEY:
                findings.append(f"{where}: restore key is not the commit this run builds on: {key!r}")
        elif "cache/save@" in uses:
            saves.append(key)
            if key != SAVE_KEY:
                findings.append(f"{where}: save key is not the measured commit: {key!r}")
        else:
            findings.append(f"{where}: a combined cache step saves over the entry it restored: {uses}")
    if not restores:
        findings.append("no restore of the canonical duration store: the check would be vacuous")
    if len(saves) != 1:
        findings.append(f"the canonical store must have exactly one writer, found {saves}")
    return findings


def test_the_canonical_duration_store_is_one_exact_key_per_run() -> None:
    """Every leg resolves the same immutable entry; a miss is the quiet cold split."""
    findings = _canonical_cache_findings(workflow("ci"))
    assert not findings, "\n".join(findings)


def _replace_step(ci: Workflow, job_key: str, step_name: str, **update: object) -> Workflow:
    job = ci.jobs[job_key]
    steps = tuple(step.model_copy(update=update) if step.name == step_name else step for step in job.steps)
    return ci.model_copy(update={"jobs": {**ci.jobs, job_key: job.model_copy(update={"steps": steps})}})


@pytest.mark.parametrize(
    ("job_key", "step_name", "update", "named"),
    [
        pytest.param(
            "battery",
            _BATTERY_RESTORE,
            {"with_": {**_RESTORE_WITH, "key": "canonical-durations-${{ matrix.shard }}"}},
            "per-leg",
            id="a-restore-key-that-varies-per-shard",
        ),
        pytest.param(
            "battery",
            _BATTERY_RESTORE,
            {"with_": {**_RESTORE_WITH, "restore-keys": CANONICAL}},
            "prefix fallback",
            id="a-restore-that-keeps-its-prefix-fallback",
        ),
        pytest.param(
            "battery",
            _BATTERY_RESTORE,
            {"with_": {**_RESTORE_WITH, "fail-on-cache-miss": True}},
            "must stay quiet",
            id="a-miss-that-fails-the-run",
        ),
        pytest.param(
            "durations",
            _DURATIONS_RESTORE,
            {"with_": {**_RESTORE_WITH, "key": "canonical-durations-${{ github.run_id }}"}},
            f"{_DURATIONS_RESTORE}: restore key is not the commit this run builds on",
            id="a-second-restore-keyed-differently",
        ),
        pytest.param(
            "durations",
            _DURATIONS_SAVE,
            {
                "with_": {
                    "path": ".test_durations",
                    "key": "canonical-durations-${{ github.run_id }}-${{ github.run_attempt }}",
                }
            },
            "save key is not the measured commit",
            id="a-save-key-not-derived-from-the-measured-commit",
        ),
        pytest.param(
            "battery",
            _BATTERY_RESTORE,
            {"uses": "actions/cache@" + "a" * 40},
            "combined cache step",
            id="a-combined-cache-step-in-place-of-restore",
        ),
    ],
)
def test_a_duration_store_that_can_split_or_race_is_named(
    job_key: str, step_name: str, update: dict[str, object], named: str
) -> None:
    findings = _canonical_cache_findings(_replace_step(workflow("ci"), job_key, step_name, **update))
    assert any(named in finding for finding in findings), findings


def test_a_missing_writer_is_named() -> None:
    """The save step is the store's only writer; deleting it strands the entry."""
    ci = workflow("ci")
    job = ci.jobs["durations"]
    steps = tuple(step for step in job.steps if step.name != _DURATIONS_SAVE)
    findings = _canonical_cache_findings(
        ci.model_copy(update={"jobs": {**ci.jobs, "durations": job.model_copy(update={"steps": steps})}})
    )
    assert any("exactly one writer" in finding for finding in findings), findings
