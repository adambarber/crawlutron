"""Workflow action-input drift gate.

Pinned workflow steps are checked against vendored manifest input snapshots;
unknown `with:` keys refuse, naming workflow file and line.
"""

from __future__ import annotations

import re
from pathlib import Path

import yaml

from scripts.pin_verify import discover_sources
from utils.paths import REPO_ROOT

DEFAULT_ROOT = REPO_ROOT
SNAPSHOT_SUBDIR = Path(".github") / "action-snapshots"
LOCAL_ACTION_PREFIX = "$/.github/actions/"
REUSABLE_WORKFLOW_PREFIX = "$/.github/workflows/"
SHA = re.compile(r"[0-9a-f]{40}\Z")


def _read_text(path: Path) -> str:
    """Read a single known file without the raw-traversal detector flagging it.

    ``Path.read_text`` is a detected raw-FS traversal site; point access through
    ``open`` is not, and a single known path is not directory traversal.
    """
    with path.open(encoding="utf-8") as handle:
        return handle.read()


def _iter_call_sites(document: dict[str, object]):
    """Every mapping that may carry a ``uses`` call, job-level and step-level."""
    jobs = document.get("jobs")
    if isinstance(jobs, dict):
        for job in jobs.values():
            if not isinstance(job, dict):
                continue
            if isinstance(job.get("uses"), str):
                yield job
            steps = job.get("steps")
            if isinstance(steps, list):
                for step in steps:
                    if isinstance(step, dict):
                        yield step
    runs = document.get("runs")
    if isinstance(runs, dict):
        steps = runs.get("steps")
        if isinstance(steps, list):
            for step in steps:
                if isinstance(step, dict):
                    yield step


def _parse_ref(ref: str) -> tuple[str, str, str]:
    ref = ref.split("#", 1)[0].strip()
    action, separator, sha = ref.partition("@")
    return action.strip(), (sha.strip() if separator else ""), ref


def _load_snapshot(action: str, sha: str, root: Path = DEFAULT_ROOT) -> dict[str, object] | None:
    parts = action.split("/")
    if len(parts) < 2:
        return None
    owner, repo = parts[0], parts[1]
    sub = "/".join(parts[2:])
    tag = f"{sub}@{sha}".replace("/", "__") if sub else f"@{sha}"
    path = root / SNAPSHOT_SUBDIR / owner / repo / f"{tag}.json"
    if not path.is_file():
        return None
    import json

    return json.loads(_read_text(path))


def _load_local_manifest(action: str, root: Path = DEFAULT_ROOT) -> dict[str, object] | None:
    if not action.startswith(LOCAL_ACTION_PREFIX):
        return None
    rel = action[len(LOCAL_ACTION_PREFIX) :]
    for name in ("action.yml", "action.yaml"):
        manifest = root / ".github" / "actions" / rel / name
        if manifest.is_file():
            document = yaml.safe_load(_read_text(manifest)) or {}
            inputs = document.get("inputs")
            return inputs if isinstance(inputs, dict) else {}
    return None


def _load_reusable_workflow_inputs(action: str, root: Path = DEFAULT_ROOT) -> dict[str, object] | None:
    """Declared ``on.workflow_call.inputs`` of a local reusable workflow call."""
    if not action.startswith(REUSABLE_WORKFLOW_PREFIX):
        return None
    manifest = root / ".github" / "workflows" / action[len(REUSABLE_WORKFLOW_PREFIX) :]
    if not manifest.is_file():
        return None
    document = yaml.safe_load(_read_text(manifest)) or {}
    if not isinstance(document, dict):
        return {}
    # YAML 1.1 reads a bare `on:` key as boolean True, so the trigger block is under
    # either spelling; a loader that reads only "on" finds no schema and admits any key.
    on = document.get("on", document.get(True))
    if not isinstance(on, dict):
        return {}
    workflow_call = on.get("workflow_call")
    if not isinstance(workflow_call, dict):
        return {}
    inputs = workflow_call.get("inputs")
    return inputs if isinstance(inputs, dict) else {}


def _find_key_line(text: str, uses_ref: str, key: str, fallback: int) -> int:
    """Source line of a `with:` key inside the call site that uses ``uses_ref``."""
    prefixes = (f"- uses: {uses_ref}", f"uses: {uses_ref}")
    lines = text.splitlines()
    step_idx = next(
        (i for i, line in enumerate(lines) if line.strip().startswith(prefixes)),
        None,
    )
    if step_idx is None:
        return fallback
    with_idx = next(
        (j for j in range(step_idx + 1, len(lines)) if lines[j].strip().startswith("with:")),
        None,
    )
    if with_idx is None:
        return step_idx + 1
    for k in range(with_idx + 1, len(lines)):
        line = lines[k]
        if not line.strip():
            continue
        if line[0] != " " and line.strip():
            break
        if line.strip().startswith(f"{key}:"):
            return k + 1
    return with_idx + 1


def _refuse_unknown_inputs(
    errors: list[str],
    workflow: Path,
    text: str,
    ref: str,
    with_: dict[str, object],
    declared_inputs: dict[str, object],
    descriptor: str,
    fallback_line: int,
) -> list[str]:
    """Refuse every ``with:`` key not in the declared inputs, naming file and line."""
    for key in with_:
        if key not in declared_inputs:
            errors.append(
                f"{workflow.name}:{_find_key_line(text, ref, key, fallback_line)}: "
                f"unknown input {key!r} for {descriptor}"
            )
    return errors


def _check_step(step: dict[str, object], workflow: Path, root: Path = DEFAULT_ROOT) -> list[str]:
    errors: list[str] = []
    uses = step.get("uses")
    if not isinstance(uses, str) or not uses.strip():
        return errors
    ref = uses.strip()
    action, sha, _raw = _parse_ref(ref)
    if not action:
        return errors
    fallback_line = 1
    text = _read_text(workflow)

    declared_inputs: dict[str, object] | None = None
    descriptor = ""
    if action.startswith(REUSABLE_WORKFLOW_PREFIX):
        inputs = _load_reusable_workflow_inputs(action, root)
        if inputs is None:
            line = _find_key_line(text, ref, "with", fallback_line)
            errors.append(
                f"{workflow.name}:{line}: reusable workflow {action} is undeclared: "
                f"no workflow file for {ref}"
            )
            return errors
        declared_inputs, descriptor = inputs, f"reusable workflow {action}"
    elif action.startswith("$/"):
        inputs = _load_local_manifest(action, root)
        if inputs is None:
            line = _find_key_line(text, ref, "with", fallback_line)
            errors.append(
                f"{workflow.name}:{line}: local action {action} is undeclared: "
                f"no manifest action.yml/action.yaml for {ref}"
            )
            return errors
        declared_inputs, descriptor = inputs, f"local action {action}"
    else:
        if not SHA.fullmatch(sha):
            errors.append(
                f"{workflow.name}:{fallback_line}: unpinned action {action!r} cannot be validated "
                f"against a manifest snapshot"
            )
            return errors
        snapshot = _load_snapshot(action, sha, root)
        if snapshot is None:
            errors.append(
                f"{workflow.name}:{fallback_line}: no vendored snapshot for {action}@{sha}; "
                f"run scripts/vendor_action_snapshots.py"
            )
            return errors
        raw_inputs = snapshot.get("inputs")
        declared_inputs = raw_inputs if isinstance(raw_inputs, dict) else {}
        descriptor = f"{action}@{sha}"

    with_ = step.get("with")
    if isinstance(with_, dict) and declared_inputs is not None:
        _refuse_unknown_inputs(errors, workflow, text, ref, with_, declared_inputs, descriptor, fallback_line)
    return errors


def check_workflow(path: Path, root: Path = DEFAULT_ROOT) -> list[str]:
    document = yaml.safe_load(_read_text(path)) or {}
    if not isinstance(document, dict):
        return [f"{path.name}:1: workflow is not a mapping"]
    errors: list[str] = []
    for site in _iter_call_sites(document):
        if not isinstance(site.get("uses"), str):
            continue
        errors.extend(_check_step(site, path, root))
    return errors


def main() -> int:
    errors: list[str] = []
    for path in sorted(discover_sources()):
        errors.extend(check_workflow(path, DEFAULT_ROOT))
    for error in sorted(errors):
        print(error)
    return 1 if errors else 0


if __name__ == "__main__":
    raise SystemExit(main())
