"""Render the test-harness map from the live support-module tree, one row per module.

The roster is a walk, never a typed list, and each purpose is that module's own first
docstring line: a module the tree holds cannot be absent, and a row cannot name a ghost.
"""

from __future__ import annotations

import ast
import pathlib

from scripts.generated_document import checker
from scripts.site.entry import run_as_program
from scripts.walk_primitives import files_on_disk, read_file_text
from utils.paths import REPO_ROOT
from utils.site_model import HarnessMapRefusal, escape_cell

DOCUMENT = "docs/test-harness-map.md"
DOC = REPO_ROOT / DOCUMENT
ROSTER_ROOT = "tests"
TOP_LEVEL = "tests/"
DRIFT_VERDICT = "differs from generated live inventory"
MISSING_DOCSTRING = "a support module has no docstring to describe it with"
RENDER_HINT = (
    "Derived from the live tree: the roster is a walk of `tests/` for support modules, and "
    "each purpose is that module's own first docstring line. Re-render with "
    "`.venv/bin/python -m scripts.site.test_harness_map --render`."
)


def support_modules(root: pathlib.Path = REPO_ROOT) -> tuple[pathlib.Path, ...]:
    """Every ``_*.py`` support module under ``tests/``, by directory, derived from the disk."""
    base = root / ROSTER_ROOT
    found = [
        path
        for path in files_on_disk(base, "*.py")
        if path.name.startswith("_") and path.name != "__init__.py"
    ]
    if not found:
        raise HarnessMapRefusal(MISSING_DOCSTRING, f"{base}: the walk found no support modules")
    return tuple(sorted(found, key=lambda path: path.relative_to(base).as_posix()))


def purpose(path: pathlib.Path) -> str:
    """The module docstring's first complete sentence, which is the only description this page trusts."""
    try:
        parsed = ast.parse(read_file_text(path))
    except SyntaxError as broken:
        raise SyntaxError(f"{path.name}: {broken}") from broken
    document = ast.get_docstring(parsed) or ""
    text = " ".join(document.split())
    if not text:
        raise HarnessMapRefusal(
            MISSING_DOCSTRING, f"{path.name}: open the module with a one-line docstring saying what it is"
        )
    return escape_cell(_first_sentence(text))


def _first_sentence(text: str) -> str:
    """Everything up to the first sentence break, so a wrapped docstring is never cut mid-clause."""
    limit = 240
    for index, char in enumerate(text[:limit]):
        if (
            char == "."
            and text[index + 1 : index + 3].startswith(" ")
            and text[index + 2 : index + 3].isupper()
        ):
            return text[: index + 1]
    return text if len(text) <= limit else f"{text[:limit].rsplit(' ', 1)[0]}…"


def section_title(directory: str) -> str:
    """The heading for one directory of the roster: top level keeps its own name."""
    return "tests/ (top level)" if directory == "." else f"tests/{directory}/"


def sections(root: pathlib.Path = REPO_ROOT) -> tuple[tuple[str, tuple[tuple[str, str], ...]], ...]:
    """The roster grouped by directory, top level first and every other directory alphabetical."""
    base = root / ROSTER_ROOT
    grouped: dict[str, list[tuple[str, str]]] = {}
    for path in support_modules(root):
        directory = path.relative_to(base).parent.as_posix()
        grouped.setdefault(directory, []).append((path.stem, purpose(path)))
    ordered = sorted(grouped, key=lambda name: (name != ".", name))
    return tuple((section_title(name), tuple(grouped[name])) for name in ordered)


def render(root: pathlib.Path = REPO_ROOT) -> str:
    """The whole map: a heading, the derived count, and one table per directory."""
    grouped = sections(root)
    total = sum(len(rows) for _, rows in grouped)
    lines = [
        "# Test harness module map",
        "",
        "One line per support module under `tests/`. " + RENDER_HINT,
        "",
        f"The tree holds **{total}** support modules in **{len(grouped)}** directories.",
        "This page is a directory of what the harness already owns, not a tutorial — see",
        '`docs/testing.md` for the design "why".',
        "",
    ]
    for title, rows in grouped:
        lines.extend([f"## {title}", "", "| Module | Purpose |", "| --- | --- |"])
        lines.extend(f"| `{name}` | {describe} |" for name, describe in rows)
        lines.append("")
    return "\n".join(lines).rstrip("\n") + "\n"


main = checker(default=lambda: DOC, render=render, refusal=HarnessMapRefusal, verdict=DRIFT_VERDICT)


run_as_program(globals())
