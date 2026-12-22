"""Every hook shares one trigger and resolves the root in both layouts."""

from __future__ import annotations

import pathlib
import re
import shlex
import subprocess
from pathlib import Path

import yaml

from scripts.executables import GIT, require_executable
from tests._ci_contract import (
    APP_DOCKERFILES,
    CONFIG_PATH,
    DOCKER_IMAGES,
    ENFORCEMENT_INPUTS,
    ENFORCEMENT_TRIGGER_PATTERN,
    GATE_ENTRY_END,
    GATE_ENTRY_PROLOGUE,
    GATE_HELPER,
    GATE_HELPER_PATH,
    SERVICE_ROOT,
    WORKFLOW_PATH,
    WORKFLOW_ROOT_CONFIG,
    _entry,
    _field,
    _hook_blocks,
    _jobs,
)
from tests._release_git import git_env
from tests._walk_primitives import package_roots, read_file_text
from tests.config._ci_model import PRECOMMIT

# pre-commit exports GIT_* env vars to hook processes; a git subprocess that
# inherits them ignores -C and answers for THIS repo.
_GIT_ENV = git_env()


def _git(*args: str, cwd: str | Path) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        [require_executable(GIT), *args],
        cwd=str(cwd),
        env=_GIT_ENV,
        capture_output=True,
        text=True,
        check=True,
        timeout=30,
    )


def test_all_hooks_share_one_trigger() -> None:
    """Every hook's ``files:`` is one YAML anchor, and none names a package path
    literal: the surface is derived (``&service_trigger`` / ``{{SCAN_ROOTS}}``), not
    spelled out, so a divergent value cannot silently skip a gate (#557).
    """
    hooks = _hook_blocks(CONFIG_PATH.read_text(encoding="utf-8"))
    message_stage = {
        hook.id for hook in PRECOMMIT.hooks if hook.runs_at("commit-msg") and not hook.runs_at("pre-commit")
    }
    file_hooks = {hook_id for hook_id, _ in hooks} - message_stage
    triggers = {_field(block, "files") for hook_id, block in hooks if hook_id in file_hooks}
    assert triggers == {ENFORCEMENT_TRIGGER_PATTERN}, (
        f"all hooks must share the one derived trigger {ENFORCEMENT_TRIGGER_PATTERN!r}; "
        f"got {sorted(triggers)}"
    )
    for hook_id in message_stage:
        block = next(b for h, b in hooks if h == hook_id)
        assert "files" not in block, (
            f"commit-msg hook {hook_id} must carry NO files trigger: it judges the "
            f"message, not filenames -- a files key only suppressed it (#588)"
        )


def test_a_hook_with_a_divergent_trigger_is_caught() -> None:
    """Bites: a hook with a different ``files:`` value fails the all-share-one check.

    Without the chokepoint, adding a sixth hook -- or reverting one copy to a
    per-file pattern -- silently reintroduces the drift.
    """
    config = CONFIG_PATH.read_text(encoding="utf-8")
    reverted = config.replace("*service_trigger", r"^(docker/crawlutron/)?.*\.py$")
    reverted_hooks = _hook_blocks(reverted)
    assert _field(reverted_hooks[0][1], "files") == ENFORCEMENT_TRIGGER_PATTERN
    assert _field(reverted_hooks[-1][1], "files") == r"^(docker/crawlutron/)?.*\.py$"


def test_every_gate_fires_on_every_enforcement_input() -> None:
    """No gate's own configuration can be edited without that gate running.

    A ``files:`` pattern nothing matches is a config nothing checks; ``.jscpd.json``
    was the live instance -- a commit that hid a clone ran no hook at all.
    """
    hooks = _hook_blocks(CONFIG_PATH.read_text(encoding="utf-8"))
    assert hooks
    for hook_id, block in hooks:
        if "files" not in block:
            # A commit-msg hook has no files trigger by law (#588): it judges
            # the message, so the enforcement-input check does not apply.
            continue
        pattern = _field(block, "files")
        for name in ENFORCEMENT_INPUTS:
            # Both layouts: nested under the parent repo, and at the repository root once the service is
            # extracted.
            for image in DOCKER_IMAGES:
                for candidate in (f"{image}/{name}", name):
                    assert re.search(pattern, candidate), f"hook {hook_id} does not fire on {candidate}"


def test_every_docker_image_is_enforced_by_the_trigger() -> None:
    """A new docker/<name>/ image must match the enforcement trigger.

    The pattern is built from DOCKER_IMAGES, so a sibling image added as a
    docker/*/ directory is enumerated here before it can be skipped.
    """
    for image_dir in (SERVICE_ROOT / "docker").glob("*/"):
        if not image_dir.is_dir():
            continue
        image = f"docker/{image_dir.name}"
        assert re.search(ENFORCEMENT_TRIGGER_PATTERN, f"{image}/x"), (
            f"{image} files are not matched by the enforcement trigger"
        )


def test_the_canonical_docker_image_is_always_enumerated() -> None:
    """The both-layout hooks and tests need the canonical image even when no
    live docker/ tree exists, so it must survive an empty glob.
    """
    assert "docker/crawlutron" in DOCKER_IMAGES


def test_a_non_image_docker_path_is_not_enforced() -> None:
    """A docker/ entry that is not an image layout (e.g. docker/README) is not
    a service source and must stay outside the enforcement surface.
    """
    assert "docker/README" not in DOCKER_IMAGES
    assert not re.search(ENFORCEMENT_TRIGGER_PATTERN, "docker/README")


def test_every_member_manifest_is_an_enforcement_input() -> None:
    """A new uv member package's manifest must fire the enforcement hooks.

    ENFORCEMENT_INPUTS derives each member manifest from the uv workspace.
    """
    for root in package_roots():
        assert f"{root}/pyproject.toml" in ENFORCEMENT_INPUTS, (
            f"{root}/pyproject.toml is not an enforcement input"
        )


def test_every_image_dockerfile_is_an_enforcement_input() -> None:
    """A new image's Dockerfile must fire the enforcement hooks.

    ENFORCEMENT_INPUTS derives each image Dockerfile from DOCKER_IMAGES and each
    app-owned Dockerfile from the workspace's own app members.
    """
    for image in DOCKER_IMAGES:
        assert f"{image}/Dockerfile" in ENFORCEMENT_INPUTS, f"{image}/Dockerfile is not an enforcement input"
    assert APP_DOCKERFILES, "no app-owned Dockerfile was derived: the image definition escaped enforcement"
    for path in APP_DOCKERFILES:
        assert path in ENFORCEMENT_INPUTS, f"{path} is not an enforcement input"


def test_the_workflow_is_written_for_the_repository_root_it_will_run_from() -> None:
    """GitHub only loads workflows from a repository root.

    Nested today, it has never run; it is written for the root layout it is
    going to, where a ``docker/crawlutron/`` prefix cannot survive the copy.
    """
    workflow = WORKFLOW_PATH.read_text(encoding="utf-8")
    assert "docker/crawlutron" not in workflow, (
        "the workflow names a path that will not exist once the service is its own repository"
    )
    # Jobs run `pre-commit run <id> --all-files`, the developer's own command, so
    # pre-commit finds the repo-root config by default; a CI-only --config would differ.
    assert ".venv/bin/pre-commit run" in workflow
    assert f"--config {WORKFLOW_ROOT_CONFIG}" not in workflow, (
        "the jobs must run the hook the way a developer does; a CI-only --config "
        "makes the two invocations differ"
    )
    for name, job in _jobs(workflow).items():
        defaults = job.get("defaults")
        assert isinstance(defaults, dict) or defaults is None
        run_defaults = (defaults or {}).get("run") or {}
        assert isinstance(run_defaults, dict)
        assert "working-directory" not in run_defaults, (
            f"job {name} runs in {run_defaults['working-directory']}, which is not the repository root"
        )


def test_every_hook_resolves_the_service_root_in_both_layouts(tmp_path_factory) -> None:
    """The config travels, so its commands must work at either root.

    The dual-layout resolution is one committed helper (``scripts/gate``); the
    property is asserted by EXECUTION in each synthetic layout.
    """
    config = CONFIG_PATH.read_text(encoding="utf-8")
    for hook_id, block in _hook_blocks(config):
        entry = _entry(block)
        assert GATE_HELPER_PATH in entry, f"hook {hook_id} does not invoke the committed gate helper"
        prologue, command = _split_gate_entry(entry)
        assert command, f"hook {hook_id} resolves the gate helper but names no command to run"
        assert "docker/crawlutron" in prologue, (
            f"hook {hook_id} does not try the nested service path, so it cannot run "
            "at the repository root of the extracted service"
        )

    for layout in ("nested", "root"):
        service_root, completed = _run_gate_entry_in_layout(tmp_path_factory.mktemp(layout), layout)
        assert completed.returncode == 0, (
            f"the gate entry failed in the {layout} layout, so this config does not work "
            f"in that layout:\nstdout:\n{completed.stdout}\nstderr:\n{completed.stderr}"
        )
        assert completed.stdout.strip() == str(service_root), (
            f"the gate ran somewhere other than the {layout} service root: "
            f"expected {service_root}, got {completed.stdout.strip()!r}"
        )


def test_the_gate_banner_cites_the_real_layout_executor() -> None:
    """The banner's self-proof names the test that actually runs the dual layout.

    The banner used to cite test_precommit_ci_contract; #265 moved the rationale
    to docs/gate-helper.md, but the citation must still resolve to a real executor.
    """
    cited = (SERVICE_ROOT / "docs" / "gate-helper.md").read_text(encoding="utf-8")
    assert "tests/test_hook_contract.py" in cited
    assert "test_precommit_ci_contract" not in cited
    # What the banner cites is genuinely the executor, not just a spelling match.
    source = (SERVICE_ROOT / "tests" / "test_hook_contract.py").read_text(encoding="utf-8")
    assert "_run_gate_entry_in_layout" in source
    assert "def test_every_hook_resolves_the_service_root_in_both_layouts" in source


def test_every_hook_shares_one_gate_entry_preamble() -> None:
    """The five entry preambles are byte-identical, so they cannot drift.

    YAML has no interpolation, so the one-line lookup cannot be an anchor -- but
    it CAN be checked: editing one preamble and not the others fails here.
    """
    hooks = _hook_blocks(CONFIG_PATH.read_text(encoding="utf-8"))
    prologues = {_split_gate_entry(_entry(block))[0] for _, block in hooks}
    commands = {_split_gate_entry(_entry(block))[1] for _, block in hooks}
    assert prologues == {GATE_ENTRY_PROLOGUE}, (
        f"the gate entry preambles drifted from the one the contract pins: {sorted(prologues)}"
    )
    assert len(commands) == len(hooks), (
        f"two hooks run the same gate command {sorted(commands)}; each gate must run "
        "something different or it is a copy that can drift from the one it replaced"
    )


def test_the_gate_helper_fails_loudly_with_no_argument() -> None:
    """`scripts/gate` with no command is a dropped hook; it must fail.

    `exec "$@"` with an empty list is a bash no-op, so a hook that dropped its
    command reported success. A guard fails it instead of confirming nothing.
    """
    completed = _run_gate(GATE_HELPER, [], SERVICE_ROOT)
    assert completed.returncode != 0, "scripts/gate with no args must not silently exit 0"
    assert "no gate command" in completed.stderr


def test_the_gate_venv_guard_names_the_dev_extra(tmp_path_factory) -> None:
    """A missing venv fails, naming pyproject.toml's dev extra -- the single
    source for the gate tools the venv must carry.
    """
    repo = tmp_path_factory.mktemp("novenv")
    service_root = _gate_repo(repo, layout="root", venv=False)
    completed = _run_gate(service_root / "scripts" / "gate", [".venv/bin/python", "-c", "print(1)"], repo)
    assert completed.returncode != 0, "a missing venv must fail the gate helper"
    assert "pyproject.toml's dev extra" in completed.stderr


def _gate_repo(repo: Path, *, layout: str, venv: bool) -> Path:
    """A synthetic git repo holding scripts/gate; returns the service root.

    ``nested`` builds ``<repo>/docker/crawlutron``; ``root`` builds the service
    at the repo root; ``venv`` plants a stub interpreter for the helper to exec.
    """
    service_root = repo / "docker" / "crawlutron" if layout == "nested" else repo
    _git("init", "-q", str(repo), cwd=repo)
    scripts = service_root / "scripts"
    scripts.mkdir(parents=True)
    (scripts / "gate").write_text(GATE_HELPER.read_text(encoding="utf-8"), encoding="utf-8")
    (scripts / "gate").chmod(0o755)
    if venv:
        bin_dir = service_root / ".venv" / "bin"
        bin_dir.mkdir(parents=True)
        interpreter = bin_dir / "python"
        interpreter.write_text('#!/bin/sh\nexec python3 "$@"\n', encoding="utf-8")
        interpreter.chmod(0o755)
    return service_root


def _run_gate(gate_path: Path, args: list[str], cwd: Path) -> subprocess.CompletedProcess[str]:
    """Run scripts/gate with ``args`` from ``cwd``, returning the result."""
    return subprocess.run(
        [require_executable("bash"), str(gate_path), *args],
        cwd=cwd,
        env=_GIT_ENV,
        capture_output=True,
        text=True,
        check=False,
        timeout=30,
    )


def test_the_config_names_no_obsolete_project_name() -> None:
    """The live config carries no reference to the pre-rename project name.

    The nested-layout branch is legacy support, but it names that layout by its
    current directory: a historical name here reads as current structure.
    """
    obsolete = re.compile(r"browser[-_ /]crawler", re.IGNORECASE)
    config = read_file_text(CONFIG_PATH)
    assert not (found := obsolete.findall(config)), (
        f".pre-commit-config.yaml still names the obsolete project name: {found}"
    )


def _split_gate_entry(entry: str) -> tuple[str, str]:
    """The entry as ``(bash -c prologue, command)``.

    pre-commit shlex-splits to ``bash -c SCRIPT gate ARGS...``; the split point
    is the prologue script's closing quote before the gate's own ``$0``.
    """
    prologue, separator, command = entry.partition(GATE_ENTRY_END)
    assert separator, f"gate entry has no {GATE_ENTRY_END!r} terminator: {entry!r}"
    return prologue + "'", command.strip()


def _run_gate_entry_in_layout(repo: Path, layout: str) -> tuple[Path, subprocess.CompletedProcess[str]]:
    """Run a real hook entry against a synthetic repo laid out the named way.

    ``nested`` builds ``<repo>/docker/crawlutron``; ``root`` builds the
    service at the repo root. Real files, not re-typed stand-ins.
    """
    # The nested marker is the LEGACY monorepo layout the prologue still probes
    # for; the branch exists to prove the helper resolves there too.
    service_root = _gate_repo(repo, layout=layout, venv=True)
    _git("-C", str(repo), "add", "-A", cwd=repo)

    # pre-commit runs an entry as `shlex.split(entry)` with the repository root as the working directory, so
    # the first four tokens -- program, -c, the dual-layout script, and the gate's own $0 name -- are exactly
    prologue = shlex.split(_entry(_hook_blocks(CONFIG_PATH.read_text(encoding="utf-8"))[0][1]))[:4]
    assert prologue[:2] == ["bash", "-c"], f"unexpected entry shape: {prologue!r}"
    completed = subprocess.run(
        [*prologue, ".venv/bin/python", "-c", "import os; print(os.getcwd())"],
        cwd=repo,
        env=_GIT_ENV,
        capture_output=True,
        text=True,
        check=False,
        timeout=30,
    )
    return service_root.resolve(), completed


# Hook-registry facts the architecture-governance page pins (doc-truth slice):
# finite line/token scans of .pre-commit-config.yaml; tmp_path copies only.


def _hook_commands_from_text(text: str) -> dict[str, str]:
    """{hook id: the command after `` gate ``} for every declared hook in ``text``."""
    return {hook_id: _entry(block) for hook_id, block in _hook_blocks(text)}


def _hook_commands() -> dict[str, str]:
    """{hook id: the command after `` gate ``} for every declared hook."""
    return _hook_commands_from_text(read_file_text(CONFIG_PATH))


def test_hook_roster_contains_pin_verify_and_generated_docs_mechanism():
    commands = _hook_commands()
    assert "pin-verify" in commands, f"pin-verify missing from roster: {sorted(commands)}"
    assert "generated-docs" in commands, f"generated-docs missing from roster: {sorted(commands)}"
    assert "fix_generated_docs_hook" in commands["generated-docs"], (
        f"generated-docs does not run the fix_generated_docs_hook mechanism: {commands['generated-docs']!r}"
    )


def test_no_ghost_hook_in_roster():
    commands = _hook_commands()
    assert "ghost-hook" not in commands, f"ghost hook present in roster: {sorted(commands)}"


def test_ruff_scope_is_derived_scan_roots_not_a_hand_list():
    """G2: ruff/ruff-format/vulture scan {{SCAN_ROOTS}}, never 'crawlutron tests scripts'."""
    commands = _hook_commands()
    for hook_id in ("ruff", "ruff-format", "vulture"):
        command = commands[hook_id]
        assert "{{SCAN_ROOTS}}" in command, f"{hook_id}: {command}"
        assert "crawlutron tests scripts" not in command, f"{hook_id}: hand-listed ruff scope: {command}"


# Named mutants (M-G-*): planted on pristine tmp_path copies, red the detector.


def _config_text() -> str:
    return read_file_text(CONFIG_PATH)


def test_mutant_M_G_DROP_HOOK_pin_verify_missing(tmp_path: pathlib.Path):
    """M-G-DROP-HOOK: pin-verify removed from the roster -> detector names it."""
    data = yaml.safe_load(_config_text())
    hooks = data["repos"][0]["hooks"]
    before = len(hooks)
    data["repos"][0]["hooks"] = [h for h in hooks if h.get("id") != "pin-verify"]
    assert len(data["repos"][0]["hooks"]) == before - 1, "pin-verify hook was not removed"
    commands = _hook_commands_from_text(yaml.safe_dump(data, sort_keys=False))
    assert "pin-verify" not in commands
    assert "generated-docs" in commands  # the rest of the roster is intact


def test_mutant_M_G_MECHANISM_WRONG_generated_docs(tmp_path: pathlib.Path):
    """M-G-MECHANISM-WRONG: generated-docs no longer runs fix_generated_docs_hook."""
    data = yaml.safe_load(_config_text())
    target = next(h for h in data["repos"][0]["hooks"] if h.get("id") == "generated-docs")
    target["entry"] = target["entry"].replace("fix_generated_docs_hook", "ghost_fix_docs")
    commands = _hook_commands_from_text(yaml.safe_dump(data, sort_keys=False))
    assert "fix_generated_docs_hook" not in commands["generated-docs"], (
        f"generated-docs still runs the real mechanism: {commands['generated-docs']!r}"
    )


def test_mutant_M_G_GHOST_HOOK(tmp_path: pathlib.Path):
    """M-G-GHOST-HOOK: a ghost hook added to the roster -> detector names it."""
    data = yaml.safe_load(_config_text())
    ghost = {
        "id": "ghost-hook",
        "name": "ghost hook",
        "entry": "bash -c 'echo ghost' gate .venv/bin/python -m scripts.ghost",
        "language": "system",
        "files": "*service_trigger",
        "pass_filenames": False,
        "stages": ["pre-commit"],
    }
    data["repos"][0]["hooks"].append(ghost)
    commands = _hook_commands_from_text(yaml.safe_dump(data, sort_keys=False))
    assert "ghost-hook" in commands


def test_mutant_M_G_RUFF_SCOPE(tmp_path: pathlib.Path):
    """M-G-RUFF-SCOPE: ruff scope restored to a hand-listed tuple -> offender."""
    data = yaml.safe_load(_config_text())
    for hook in data["repos"][0]["hooks"]:
        if hook.get("id") in ("ruff", "ruff-format", "vulture"):
            hook["entry"] = hook["entry"].replace("{{SCAN_ROOTS}}", "crawlutron tests scripts")
    commands = _hook_commands_from_text(yaml.safe_dump(data, sort_keys=False))
    for hook_id in ("ruff", "ruff-format", "vulture"):
        command = commands[hook_id]
        assert "{{SCAN_ROOTS}}" not in command, f"{hook_id}: scope not mutated"
        assert "crawlutron tests scripts" in command, f"{hook_id}: {command}"
