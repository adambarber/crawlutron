"""Reading a workflow document: the one parser every CI enforcement check shares."""

from __future__ import annotations

from pathlib import Path

import yaml

from tests._walk_primitives import read_file_text


def workflow_document(path: Path) -> dict[object, object]:
    """One workflow file, parsed. The single reader, so every check sees one shape."""
    document = yaml.safe_load(read_file_text(path))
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
    """The ``on`` block as a mapping, from each spelling GitHub accepts.

    YAML 1.1 parses the bare key ``on`` as boolean ``True``; a single string or a list is
    shorthand for a trigger with no configuration, so both become the equivalent mapping.
    """
    raw = document.get("on")
    if raw is None:
        raw = document.get(True)
    if isinstance(raw, str):
        return {raw: {}}
    if isinstance(raw, list):
        return {name: {} for name in raw if isinstance(name, str)}
    return mapping(raw, "an 'on' trigger")
