"""The environment-knob walk the documentation gates share.

Declared support surface (#476): the knob-contract, doc-contract and env-documentation modules import
these from here, not from each other; the reader detector is ``scripts.env_knob_walk`` (#2275).
"""

from __future__ import annotations

import ast
import pathlib
import re

from scripts.env_knob_walk import app_consumed_names, reader_reference, script_consumed_names
from tests._walk_primitives import discovered_files
from tests.chokepoint_paths import REPO_ROOT

__all__ = [
    "_KNOB_PATTERN",
    "_consumed_knobs",
    "_dockerfile_knobs",
    "_image_dockerfiles",
    "documented_env_values",
]

_KNOB_PATTERN = re.compile(r"\bCRAWLUTRON_[A-Z0-9_]+\b")

#: Valid uppercase/digit/underscore knob-name suffix after the ``CRAWLUTRON_`` prefix.
_KNOB_SUFFIX_CHARS = frozenset("ABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789_")


def documented_env_values(text: str) -> dict[str, str]:
    """Parse CRAWLUTRON_*=value lines from .env.example-shaped text.

    Strip, skip blanks/comments, check the prefix, keep the value after =.
    """
    values: dict[str, str] = {}
    for line in text.splitlines():
        stripped = line.strip()
        if not stripped or stripped.startswith("#"):
            continue
        name, sep, value = stripped.partition("=")
        if not sep:
            continue  # malformed line with no ``="
        if not name.startswith("CRAWLUTRON_"):
            continue
        suffix = name[len("CRAWLUTRON_") :]
        if not suffix or not set(suffix) <= _KNOB_SUFFIX_CHARS:
            continue  # name does not abut ``="
        values[name] = value.strip()
    return values


def _environment_reader_reference(tree: ast.AST, node: ast.Constant) -> str | None:
    """The knob ``node`` reaches through an environment reader; the scripts walk's answer.

    Delegated so production's render and these documentation gates cannot fork: a second
    reader detector is how the two sets drift apart (#2275).
    """
    return reader_reference(tree, node)


def _consumed_knobs() -> set[str]:
    """Every ``CRAWLUTRON_*`` name app/ actually reads from the environment."""
    return set(app_consumed_names())


def _dockerfile_knobs(dockerfiles: tuple[pathlib.Path, ...]) -> set[str]:
    """Every ``CRAWLUTRON_*`` name a container command in these images runs under."""
    names: set[str] = set()
    for dockerfile in dockerfiles:
        for line in dockerfile.read_text(encoding="utf-8").splitlines():
            if line.lstrip().startswith(("CMD", "ENTRYPOINT")):
                names.update(_KNOB_PATTERN.findall(line))
    return names


def _consumed_knobs_script_wide() -> set[str]:
    """The same walk including scripts/ and tracked Dockerfile consumption."""
    return _consumed_knobs() | set(script_consumed_names()) | _dockerfile_knobs(_image_dockerfiles())


def _image_dockerfiles(root: pathlib.Path = REPO_ROOT) -> tuple[pathlib.Path, ...]:
    """Every tracked image definition under ``root``, at any depth: a root-level image and an
    app-owned one are both consumed by the deployment the same way.
    """
    files = discovered_files(root, "*Dockerfile")
    if not files:
        raise AssertionError(f"no tracked image definition under {root}: the walk found nothing")
    return files
