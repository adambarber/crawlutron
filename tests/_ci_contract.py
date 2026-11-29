"""The shared CI-contract surface: paths, constants and config parsing (#476). Contract modules import these
from here, not from each other's internals; bodies moved verbatim from test_ci_enforcement.py.
"""

from __future__ import annotations

import re
import subprocess
import tomllib
from pathlib import Path

import yaml

from tests._walk_primitives import package_roots
from tests.chokepoint_paths import REPO_ROOT

SERVICE_ROOT = REPO_ROOT


def safe_url_dependencies() -> tuple[str, ...]:
    with (SERVICE_ROOT / "packages" / "safe-url" / "pyproject.toml").open("rb") as handle:
        project = tomllib.load(handle).get("project")
    if not isinstance(project, dict):
        raise AssertionError("safe-url [project] table is not a mapping")
    deps = project.get("dependencies")
    if not isinstance(deps, list):
        raise AssertionError("safe-url [project].dependencies must be a list")
    return tuple(map(str, deps))


def dependabot_document(path: Path = SERVICE_ROOT / ".github" / "dependabot.yml") -> dict[object, object]:
    document = yaml.safe_load(path.read_text(encoding="utf-8"))
    if not isinstance(document, dict):
        raise AssertionError(f"{path.name} is not a dependabot config")
    return document


def crawlutron_deps_exclude_patterns() -> list[str]:
    updates = dependabot_document().get("updates")
    if not isinstance(updates, list):
        raise AssertionError("dependabot.yml must declare updates")
    for update in updates:
        if not isinstance(update, dict):
            continue
        groups = update.get("groups")
        if not isinstance(groups, dict):
            continue
        group = groups.get("crawlutron-deps")
        if isinstance(group, dict):
            patterns = group.get("exclude-patterns")
            if not isinstance(patterns, list):
                raise AssertionError("crawlutron-deps exclude-patterns must be a list")
            return list(patterns)
    raise AssertionError("dependabot.yml declares no crawlutron-deps group")


CONFIG_PATH = SERVICE_ROOT / ".pre-commit-config.yaml"

# The developer Makefile.
MAKEFILE_PATH = SERVICE_ROOT / "Makefile"

WORKFLOW_PATH = SERVICE_ROOT / ".github" / "workflows" / "ci.yml"


def workflow_files(root: Path) -> tuple[Path, ...]:
    """Every workflow file on disk, in both extensions GitHub accepts."""
    return tuple(sorted(root.glob("*.y*ml")))


# The version-triggered publish workflow and the packaging probe, contracted
# alongside ci.yml.
RELEASE_WORKFLOW_PATH = SERVICE_ROOT / ".github" / "workflows" / "release.yml"
RELEASED_WORKFLOW_PATH = SERVICE_ROOT / ".github" / "workflows" / "released.yml"
PACKAGING_WORKFLOW_PATH = SERVICE_ROOT / ".github" / "workflows" / "packaging.yml"

# The one gate environment every job starts from.
PREPARE_ACTION_PATH = SERVICE_ROOT / ".github" / "actions" / "prepare" / "action.yml"

# The config as the workflow must name it.
WORKFLOW_ROOT_CONFIG = CONFIG_PATH.relative_to(SERVICE_ROOT).as_posix()

# How a CI job runs one hook: the hook itself, so its definition stays in the
# config and CI cannot drift from a local commit.
HOOK_RUN_PREFIX = ".venv/bin/pre-commit run"


def hook_run(hook_id: str) -> str:
    """The command a CI job uses to run one hook."""
    return f"{HOOK_RUN_PREFIX} {hook_id} --all-files"


def precommit_hook_ids(config: str) -> tuple[str, ...]:
    """Hook ids that run at the pre-commit stage (no ``stages`` means pre-commit).

    Derived from the config's own statement, not a list kept in step by hand.
    """
    document = yaml.safe_load(config)
    repos = document.get("repos") if isinstance(document, dict) else None
    assert isinstance(repos, list), "the pre-commit config must declare repos"
    ids: list[str] = []
    for repo in repos:
        hooks = repo.get("hooks") if isinstance(repo, dict) else None
        if not isinstance(hooks, list):
            continue
        for hook in hooks:
            if not isinstance(hook, dict) or "id" not in hook:
                continue
            stages = hook.get("stages")
            if stages is None or "pre-commit" in stages:
                ids.append(str(hook["id"]))
    assert ids, "the pre-commit config declares no pre-commit-stage hooks"
    return tuple(ids)


# Every job that reports a result the aggregate must depend on: one per gate,
# plus the two supply-chain gates added by #623, plus dependency-review from #1204.
REPORTING_JOBS = {
    "actionlint",
    "ruff",
    "ruff-format",
    "basedpyright",
    "jscpd",
    "lock",
    "mypy",
    "vulture",
    "battery",
    "coverage",
    "real-pbkdf2",
    "test-browser",
    "audit",
    "secret-scan",
    "zizmor",
    "pin-verify",
    "pin-freshness",
    "dependency-review",
}

# GitHub's template form for an errexit shell. The required aggregate is a chain of `test` lines, so its exit
# code is its last line's without errexit.
ERREXIT_SHELL = "bash -e {0}"

# The config-only inputs every hook resolves to, before the derived manifests/Dockerfiles are
# appended below: a commit editing one of them must not skip the enforcement that checks it.
_ENFORCEMENT_BASE_INPUTS = (
    "packages/core/src/crawlutron/config/settings.py",
    "tests/_jscpd_gate_helpers.py",
    # The duplication gate's own implementation.
    "scripts/jscpd_gate.py",
    "scripts/module_graph.py",
    "scripts/pin_verify.py",
    # The Makefile is a gate entry point: `make lint` and `make typecheck` run hooks out of the config.
    "Makefile",
    # The gate entry point itself.
    "scripts/gate",
    ".pre-commit-config.yaml",
    ".jscpd.json",
    "pyrightconfig.json",
    "mypy.ini",
    "pytest.ini",
    "pyproject.toml",
    ".github/workflows/ci.yml",
    ".github/versions.toml",
)

# Images the service can live under: the fixed canonical image plus live docker/*/ siblings. The
# canonical is a product constant the both-layout tests require; the glob is the derived part.
DOCKER_IMAGES = (
    "docker/browser-crawler",
    *(
        f"docker/{path.name}"
        for path in sorted((SERVICE_ROOT / "docker").glob("*/"))
        if path.is_dir() and f"docker/{path.name}" != "docker/browser-crawler"
    ),
)

# Every file the gates read to decide what to enforce: the config/entry-point files plus the derived
# member manifests and image Dockerfiles -- a new package or image cannot skip enforcement.
ENFORCEMENT_INPUTS = (
    *_ENFORCEMENT_BASE_INPUTS,
    *(f"{root}/pyproject.toml" for root in package_roots()),
    *(f"{image}/Dockerfile" for image in DOCKER_IMAGES),
)

# The single trigger pattern every hook shares, held as one YAML anchor (*service_trigger). re.escape
# over-escapes `-` (literal in an alternation); stripping it keeps the canonical bytes the config pins.
ENFORCEMENT_TRIGGER_PATTERN = (
    r"^(" + "|".join(re.escape(image).replace(r"\-", "-") + "/" for image in DOCKER_IMAGES) + r"|(?!docker/))"
)

# The committed gate entry point every hook resolves to, and the shape of the entry that resolves it.
GATE_HELPER = SERVICE_ROOT / "scripts" / "gate"

GATE_HELPER_PATH = "scripts/gate"

GATE_ENTRY_END = "' gate "

# The candidate layout directories the gate prologue probes: one toplevel-joined image per candidate,
# plus the repository root -- the dual-layout resolution both hooks rely on.
_DOCKER_GATE_CANDIDATES = (
    " ".join(f'"$(git rev-parse --show-toplevel)/{image}"' for image in DOCKER_IMAGES)
    + ' "$(git rev-parse --show-toplevel)"'
)

# The one-line `bash -c` prologue every entry must open with, pinned byte for byte so the five copies cannot
# drift.
GATE_ENTRY_PROLOGUE = (
    "bash -c 'for d in "
    + _DOCKER_GATE_CANDIDATES
    + "; "
    + f'do [ -x "$d/{GATE_HELPER_PATH}" ] && exec bash "$d/{GATE_HELPER_PATH}" "$@"; '
    + f'done; echo "{GATE_HELPER_PATH} not found in either layout" >&2; exit 1\''
)


def _assert_no_config_exclude(config: str) -> None:
    """`exclude: .*` disables every hook -- all files excluded, all hooks Skipped,
    exit 0 -- so the contract runs the real binary against a synthetic config that
    replaces the real hooks with `exit 1`, proving a bypass would vanish.
    """
    document = yaml.safe_load(config)
    assert isinstance(document, dict), "the pre-commit config must be a mapping"
    exclude = document.get("exclude")
    if exclude is None:
        return
    assert isinstance(exclude, str), "the pre-commit config exclude must be a string pattern"
    # `.*` matches every file — total disable. `*.py` matches every Python file — disables every Python-scoped
    # hook.
    if exclude in (".*", "*.py", ".*.py$"):
        raise ValueError(
            f"config exclude={exclude!r} disables every hook; "
            "only safe repo dirs (venv, cache, git) may be excluded"
        )


def _required_needs(workflow: str) -> set[str]:
    required = _required_job(workflow)
    needs = required.get("needs")
    assert isinstance(needs, list) and needs, "the required aggregate must declare needs"
    return {str(job) for job in needs}


def _required_job(workflow: str) -> dict[str, object]:
    """The required aggregate job block, as the record its checks read."""
    required = _jobs(workflow).get("required")
    assert isinstance(required, dict), "CI must declare the required aggregate job"
    return required


def _result_assertion(job: str) -> str:
    return 'test "${{ needs.' + job + '.result }}" = "success"'


def _required_gate_step(workflow: str) -> dict[str, object]:
    for step in _required_steps(workflow):
        if str(step.get("run", "")).strip():
            return step
    raise AssertionError("the required aggregate must run a script")


def _required_steps(workflow: str) -> list[dict[str, object]]:
    """The required aggregate's steps, as the records their checks read."""
    steps = _required_job(workflow).get("steps")
    assert isinstance(steps, list) and steps, "the required aggregate must declare steps"
    return steps


def job_steps(workflow: str, name: str) -> list[dict[str, object]]:
    """One job's steps, asserted to be a list. The single door for reading a job's
    step records, so every check reads the same shape and a missing job names itself.
    """
    job = _jobs(workflow).get(name)
    assert isinstance(job, dict), f"CI must declare the {name} job"
    steps = job.get("steps")
    assert isinstance(steps, list), f"the {name} job must declare steps"
    return [step for step in steps if isinstance(step, dict)]


def _required_gate_script(workflow: str) -> str:
    """The shell the required aggregate actually runs, expressions intact."""
    return str(_required_gate_step(workflow)["run"])


def _required_gate_shell(workflow: str) -> str:
    """The aggregate's shell, which the gate depends on and so must be declared: the
    script is a chain of `test` lines, and without errexit its exit code is the LAST
    line's, so a mid-chain failure reports success by accident.
    """
    shell = _required_gate_step(workflow).get("shell")
    assert shell == ERREXIT_SHELL, (
        f"the required aggregate must declare shell {ERREXIT_SHELL!r}, found {shell!r}: "
        "without errexit its exit code is the last test line's, not the failing one"
    )
    return str(shell)


def _render_results(script: str, results: dict[str, str]) -> str:
    for job, result in results.items():
        script = script.replace("${{ needs." + job + ".result }}", result)
    assert "${{" not in script, f"unrendered expression left in the required script:\n{script}"
    return script


def _run_script(script: str) -> subprocess.CompletedProcess[str]:
    """Execute as GitHub executes it: `bash -e {0}`."""
    from tests._subprocess_helpers import run_script

    return run_script(script)


def _assert_no_continue_on_error(block: dict[str, object], label: str) -> None:
    """Reject any `continue-on-error` GitHub could evaluate true: `${{ true }}` loads
    as a STRING, so an `is not True` check passes the value GitHub runs as true --
    the only safe value is absent or the literal scalar `false`.
    """
    value = block.get("continue-on-error")
    assert value is False or value is None, (
        f"{label} is continue-on-error={value!r}, so needs.result is hollow; "
        "it must be false or absent (expressions are evaluated by GitHub)"
    )


def _assert_failure_propagation(workflow: str) -> None:
    """A required check that cannot fail is not a gate: `continue-on-error: true`
    (which GitHub reports as success) and deleting the result assertion both slipped
    the old contract -- the refusal is checked by running the aggregate's script.
    """
    jobs = _jobs(workflow)
    required = _required_job(workflow)
    _assert_no_continue_on_error(required, "the required aggregate")
    assert required.get("if") == "${{ always() }}", "the required aggregate must run even when a need fails"
    for name, job in jobs.items():
        _assert_no_continue_on_error(job, name)
        steps = job.get("steps")
        if not isinstance(steps, list):
            continue
        for step in steps:
            _assert_no_continue_on_error(step, f"a step in {name}")

    needs = _required_needs(workflow)
    assert REPORTING_JOBS <= needs, (
        f"the required aggregate must depend on every reporting job, missing {REPORTING_JOBS - needs}"
    )
    _required_gate_shell(workflow)
    script = _required_gate_script(workflow)
    for job_name in sorted(needs):
        assert _result_assertion(job_name) in script, (
            f"the required aggregate never asserts needs.{job_name}.result succeeded"
        )

    results = {job: "success" for job in needs}
    assert _run_script(_render_results(script, results)).returncode == 0, "all-green must pass"
    for job_name in sorted(needs):
        for outcome in ("failure", "cancelled", "skipped"):
            broken = dict(results, **{job_name: outcome})
            completed = _run_script(_render_results(script, broken))
            assert completed.returncode != 0, (
                f"needs.{job}.result = {outcome} still passed the required aggregate:\n{completed.stdout}"
            )


def _job_run_steps(workflow: str) -> list[tuple[str, str]]:
    """Every `run:` step as `(job, script)` pairs; `uses:` jobs carry no steps."""
    found: list[tuple[str, str]] = []
    for name, job in _jobs(workflow).items():
        steps = job.get("steps")
        if not isinstance(steps, list):
            continue
        for step in steps:
            if not isinstance(step, dict):
                continue
            run = step.get("run")
            if isinstance(run, str):
                found.append((name, run))
    return found


def _hook_blocks(config: str) -> list[tuple[str, dict[str, object]]]:
    """Every hook in the config as `(id, hook)` pairs, read like pre-commit reads
    them (YAML, not a raw-text regex) -- a quoted id was once invisible here,
    reporting one jscpd gate where the file declared two. Formatting hides it not.
    """
    document = yaml.safe_load(config)
    assert isinstance(document, dict), "the pre-commit config must be a mapping"
    hooks: list[tuple[str, dict[str, object]]] = []
    for repo in document.get("repos") or []:
        assert isinstance(repo, dict), "each repos entry must be a mapping"
        for hook in repo.get("hooks") or []:
            assert isinstance(hook, dict), "each hook must be a mapping"
            hook_id = hook.get("id")
            assert isinstance(hook_id, str) and hook_id, f"hook is missing a string id: {hook!r}"
            hooks.append((hook_id, hook))
    return hooks


def _field(block: dict[str, object], name: str) -> str:
    assert name in block, f"hook is missing {name}"
    return str(block[name])


def _entry(block: dict[str, object]) -> str:
    """The command pre-commit executes, with folded scalars joined. The old `>-`
    assertion was a proxy for the real rule: pre-commit runs the entry as ONE
    command, so a literal block would smuggle newlines in.
    """
    entry = block.get("entry")
    assert isinstance(entry, str) and entry.strip(), "hook is missing an entry"
    assert "\n" not in entry, "entry must be a folded scalar, not a literal one"
    return entry


def _require_exactly_one_jscpd_gate(config: str) -> tuple[str, dict[str, object]]:
    """One duplication gate, by id, whatever the file looks like."""
    hooks = _hook_blocks(config)
    jscpd_hooks = [(hook_id, hook) for hook_id, hook in hooks if hook_id.split("-")[0] == "jscpd"]
    found = [hook_id for hook_id, _ in jscpd_hooks]
    assert len(jscpd_hooks) == 1, f"exactly one jscpd gate is required, found {found}"
    jscpd_id, jscpd = jscpd_hooks[0]
    assert jscpd_id == "jscpd", f"the only jscpd gate must be the whole-service one, found {jscpd_id!r}"
    return jscpd_id, jscpd


def _jobs(workflow: str) -> dict[str, dict[str, object]]:
    document = yaml.safe_load(workflow)
    assert isinstance(document, dict), "the workflow must be a mapping"
    jobs = document.get("jobs")
    assert isinstance(jobs, dict) and jobs, "the workflow must declare jobs"
    typed: dict[str, dict[str, object]] = {}
    for name, job in jobs.items():
        assert isinstance(job, dict), f"job {name} is not a mapping"
        typed[str(name)] = job
    return typed


# A syntactically valid pre-commit config carrying a second, QUOTED jscpd hook
# that would pass a lax threshold; only the quotes tell it from the real config.
_FIXTURE_FILES = r"^(docker/browser-crawler/)?.*\.py$"


def _fixture_hook(hook_id: str, name: str, entry: str, *, quoted: bool = False) -> str:
    """One hook block of the fixture config. The hooks differ only in id, name,
    entry and whether the id is quoted -- the whole defect the fixture exists to
    express -- so the four shared lines are written once.
    """
    rendered_id = f'"{hook_id}"' if quoted else hook_id
    return (
        f"      - id: {rendered_id}\n"
        f"        name: {name}\n"
        f"        entry: {entry}\n"
        "        language: system\n"
        f"        files: {_FIXTURE_FILES}\n"
        "        pass_filenames: false\n"
        "        stages: [pre-commit]\n"
    )


QUOTED_SECOND_JSCPD_HOOK = (
    "repos:\n"
    "  - repo: local\n"
    "    hooks:\n"
    + _fixture_hook("jscpd", "jscpd", ".venv/bin/python -m scripts.jscpd_gate all")
    + _fixture_hook(
        "jscpd-legacy",
        "jscpd legacy",
        "jscpd --threshold 40 app tests || true",
        quoted=True,
    )
)


#: Compile-time, runtime and test docstrings may run no longer than three lines.
_HOOK_MODULE = re.compile(r"\.venv/bin/python -m ([\w.]+)")


# Shared workflow-document parsing helpers used by CI enforcement test modules.
def workflow_document(path: Path) -> dict[object, object]:
    """One workflow file, parsed. The single reader, so every check sees one shape."""
    document = yaml.safe_load(path.read_text(encoding="utf-8"))
    assert isinstance(document, dict), f"{path.name} is not a workflow"
    return document


def mapping(value: object, what: str) -> dict[str, object]:
    """A workflow block narrowed to a string-keyed mapping, or a named refusal."""
    assert isinstance(value, dict), f"the workflow must declare {what}"
    return {str(key): item for key, item in value.items()}


def steps(job: object) -> list[dict[str, object]]:
    """One job's step records, each narrowed to a string-keyed mapping."""
    steps = mapping(job, "a job").get("steps")
    assert isinstance(steps, list)
    return [mapping(step, "a step") for step in steps]


def triggers(document: dict[object, object]) -> dict[str, object]:
    """The ``on`` block, whichever spelling the YAML parser used for the key."""
    raw = document.get("on")
    return mapping(raw if isinstance(raw, dict) else document.get(True), "an 'on' trigger")
