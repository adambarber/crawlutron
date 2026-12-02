"""A suppression naming a file the tree no longer holds must red, not linger.

An exemption table entry for a deleted module is not merely stale: if a file
reappears at that path it is silently re-armed as exempt.
"""

from __future__ import annotations

import ast
import pathlib

from tests._walk_primitives import discovered_files, read_file_text
from tests.chokepoint_paths import REPO_ROOT
from tests.invariants import _layer_skips

#: The rule keywords whose string values name exempt paths.
_SKIP_KEYWORDS = ("skip", "excludes")


def _tables() -> dict[str, tuple[str, ...]]:
    """Every skip/admission table in the layer gate, by name."""
    tables: dict[str, tuple[str, ...]] = {}
    for name, value in vars(_layer_skips).items():
        if not name.startswith(("SKIP_", "ALLOWED_")):
            continue
        if isinstance(value, (tuple, frozenset)) and all(isinstance(entry, str) for entry in value):
            tables[name] = tuple(sorted(value))
    return tables


def _module_strings(tree: ast.Module) -> dict[str, str]:
    """Every module-level name bound to a string constant."""
    strings: dict[str, str] = {}
    for node in tree.body:
        if isinstance(node, ast.Assign):
            targets = [target.id for target in node.targets if isinstance(target, ast.Name)]
        elif isinstance(node, ast.AnnAssign) and isinstance(node.target, ast.Name):
            targets = [node.target.id]
        else:
            continue
        if isinstance(node.value, ast.Constant) and isinstance(node.value.value, str):
            strings.update({target: node.value.value for target in targets})
    return strings


def _skip_paths(tree: ast.Module) -> list[tuple[int, str]]:
    """``(line, path)`` for every path a rule's ``skip``/``excludes`` spells.

    Inline literals and module-level constants both resolve, so a hand-built row
    cannot hide behind a name.
    """
    constants = _module_strings(tree)
    rows: list[tuple[int, str]] = []
    for node in ast.walk(tree):
        if not isinstance(node, ast.Call):
            continue
        for keyword in node.keywords:
            if keyword.arg not in _SKIP_KEYWORDS:
                continue
            for inner in ast.walk(keyword.value):
                if isinstance(inner, ast.Constant) and isinstance(inner.value, str):
                    rows.append((keyword.value.lineno, inner.value))
                elif isinstance(inner, ast.Name) and inner.id in constants:
                    rows.append((keyword.value.lineno, constants[inner.id]))
    return [(line, entry) for line, entry in rows if "/" in entry]


def _rule_modules() -> tuple[pathlib.Path, ...]:
    """Every invariant module that can declare a :class:`Rule`."""
    return discovered_files(REPO_ROOT / "tests" / "invariants", "*.py")


def _missing(entries: tuple[str, ...], root: pathlib.Path) -> list[str]:
    """Entries naming a path that does not exist under ``root``."""
    return [entry for entry in entries if not (root / entry.rstrip("/")).exists()]


def test_layer_exemptions_name_real_files() -> None:
    """Every row in the layer tables points at a file (or directory) that exists."""
    offenders = [
        f"{name}: {entry}" for name, entries in _tables().items() for entry in _missing(entries, REPO_ROOT)
    ]
    assert not offenders, "exemption tables name paths that no longer exist:\n" + "\n".join(offenders)


def test_every_rule_skip_names_a_real_path() -> None:
    """A ``Rule(skip=...)`` row is an exemption too, wherever the rule is declared."""
    offenders = [
        f"{path.relative_to(REPO_ROOT).as_posix()}:{line}: {entry}"
        for path in _rule_modules()
        for line, entry in _skip_paths(ast.parse(read_file_text(path)))
        if not (REPO_ROOT / entry.rstrip("/")).exists()
    ]
    assert not offenders, "rule skips name paths that no longer exist:\n" + "\n".join(offenders)


def test_the_rule_sweep_reads_rows() -> None:
    """A sweep that finds nothing would pass vacuously; the live tree holds rows."""
    rows = [row for path in _rule_modules() for row in _skip_paths(ast.parse(read_file_text(path)))]
    assert len(rows) >= 5, f"the rule-skip sweep found {len(rows)} row(s); it must read the live rows"


def test_the_tables_are_read_not_empty() -> None:
    """The gate would pass vacuously if the tables vanished; name what it reads."""
    tables = _tables()
    assert {
        "SKIP_SETTINGS",
        "SKIP_EXECUTOR",
        "SKIP_MUTABLE",
        "SKIP_EGRESS",
        "ALLOWED_SETTINGS",
        "SKIP_FRONTIER_ADMISSION",
    } <= tables.keys()


def test_a_phantom_row_is_flagged(tmp_path: pathlib.Path) -> None:
    """The bite: an exempt path with no file behind it is reported by name."""
    (tmp_path / "real.py").write_text("")
    entries = ("real.py", "gone.py")
    assert _missing(entries, tmp_path) == ["gone.py"]


def test_an_inline_rule_skip_is_read() -> None:
    """The bite: a path spelled inline in a ``skip=`` row is swept like a table row."""
    source = 'Rule(name="x", find=None, skip=frozenset({"gone/module.py"}), summary="s")\n'
    assert _skip_paths(ast.parse(source)) == [(1, "gone/module.py")]


def test_a_rule_skip_behind_a_constant_is_read() -> None:
    """A module-level constant is not a hiding place: the name resolves to its path."""
    source = '_DOOR = "gone/door.py"\nRule(name="x", find=None, skip=frozenset({_DOOR}), summary="s")\n'
    assert _skip_paths(ast.parse(source)) == [(2, "gone/door.py")]
