"""A suppression naming a file the tree no longer holds must red, not linger.

An exemption table entry for a deleted module is not merely stale: if a file
reappears at that path it is silently re-armed as exempt.
"""

from __future__ import annotations

import ast
import pathlib
from functools import cache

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

    Inline literals, module-level constants and f-string rows all resolve, so a
    hand-built row cannot hide behind a name; no row is dropped by its shape.
    """
    constants = _module_strings(tree)
    rows: list[tuple[int, str]] = []
    for node in ast.walk(tree):
        if not isinstance(node, ast.Call):
            continue
        for keyword in node.keywords:
            if keyword.arg in _SKIP_KEYWORDS:
                rows.extend(_rows_from(keyword.value, constants))
    return rows


def _rows_from(value: ast.expr, constants: dict[str, str]) -> list[tuple[int, str]]:
    """Every row one ``skip``/``excludes`` value spells, one per comprehension item."""
    rows: list[tuple[int, str]] = []
    for binding in _comprehension_bindings(value):
        stack: list[ast.expr] = [value]
        while stack:
            node = stack.pop()
            if isinstance(node, ast.JoinedStr):
                rows.extend(_joined_rows(node, {**constants, **binding}))
            elif isinstance(node, ast.Constant) and isinstance(node.value, str):
                rows.append((node.lineno, node.value))
            elif isinstance(node, ast.Name) and node.id in {**constants, **binding}:
                rows.append((node.lineno, {**constants, **binding}[node.id]))
            else:
                stack.extend(child for child in ast.iter_child_nodes(node) if isinstance(child, ast.expr))
    return rows


def _comprehension_bindings(value: ast.expr) -> list[dict[str, str]]:
    """The literal values a comprehension binds, one mapping per iteration."""
    bindings: list[dict[str, str]] = [{}]
    for node in ast.walk(value):
        if not isinstance(node, ast.comprehension) or not isinstance(node.target, ast.Name):
            continue
        items = [
            element.value
            for element in ast.walk(node.iter)
            if isinstance(element, ast.Constant) and isinstance(element.value, str)
        ]
        if items:
            bindings = [{**binding, node.target.id: item} for binding in bindings for item in items]
    return bindings


def _joined_rows(value: ast.JoinedStr, constants: dict[str, str]) -> list[tuple[int, str]]:
    """An f-string is ONE row per format hole; an unresolvable hole is refused, never
    dropped -- a row this sweep cannot name would be an unchecked exemption.
    """
    rows: list[tuple[int, str]] = []
    prefix = ""
    for index, part in enumerate(value.values):
        if isinstance(part, ast.Constant) and isinstance(part.value, str):
            prefix += part.value
        elif isinstance(part, ast.FormattedValue):
            hole = part.value
            name = constants.get(hole.id) if isinstance(hole, ast.Name) else None
            if name is None:
                raise AssertionError(
                    f"line {value.lineno}: an f-string exemption row has a hole "
                    f"({ast.unparse(hole)}) this sweep cannot resolve to a literal"
                )
            tail = value.values[index + 1] if index + 1 < len(value.values) else None
            after = tail.value if isinstance(tail, ast.Constant) and isinstance(tail.value, str) else ""
            rows.append((value.lineno, f"{prefix}{name}{after}"))
    return rows


def _resolves(entry: str, root: pathlib.Path) -> bool:
    """A row names a real target: repo-relative with a separator, else a basename.

    A basename row is still an exemption (``skip={"gone.py"}``), so it is
    existence-checked against the tree rather than dropped (#1880).
    """
    target = entry.rstrip("/")
    if (root / target).exists():
        return True
    if "/" in entry:
        return False
    return target in _basenames(root)


@cache
def _basenames(root: pathlib.Path) -> frozenset[str]:
    """Every python file name under ``root``: what a basename-only row may name."""
    return frozenset(path.name for path in discovered_files(root, "*.py"))


def _rule_modules() -> tuple[pathlib.Path, ...]:
    """Every invariant module that can declare a :class:`Rule`."""
    return discovered_files(REPO_ROOT / "tests" / "invariants", "*.py")


def _missing(entries: tuple[str, ...], root: pathlib.Path) -> list[str]:
    """Entries naming a path that does not exist under ``root``."""
    return [entry for entry in entries if not _resolves(entry, root)]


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
        if not _resolves(entry, REPO_ROOT)
    ]
    assert not offenders, "rule skips name paths that no longer exist:\n" + "\n".join(offenders)


def test_the_rule_sweep_reads_rows() -> None:
    """A sweep that finds nothing would pass vacuously; the live tree holds rows."""
    rows = [row for path in _rule_modules() for row in _skip_paths(ast.parse(read_file_text(path)))]
    assert len(rows) >= 5, f"the rule-skip sweep found {len(rows)} row(s); it must read the live rows"


def test_the_sweep_reads_basename_rows_too() -> None:
    """Both spellings are rows: a slashless exemption was dropped before the check."""
    rows = [entry for path in _rule_modules() for _, entry in _skip_paths(ast.parse(read_file_text(path)))]
    assert any("/" in entry for entry in rows), "no repo-relative row was read"
    assert any("/" not in entry for entry in rows), "no basename row was read; the sweep dropped them"


def test_a_phantom_basename_row_is_flagged(tmp_path: pathlib.Path) -> None:
    """The bite: ``skip={"gone.py"}`` is an exemption too, and a phantom one reds."""
    (tmp_path / "real.py").write_text("")
    assert _missing(("real.py", "gone.py"), tmp_path) == ["gone.py"]


def test_an_f_string_row_is_read_per_hole() -> None:
    """The bite: an f-string row is one row per hole, not its literal fragments."""
    source = (
        'Rule(name="x", find=None, skip=frozenset(f"pkg/{name}.py" for name in ("a", "b")), summary="s")\n'
    )
    assert _skip_paths(ast.parse(source)) == [(1, "pkg/a.py"), (1, "pkg/b.py")]


def test_a_basename_rule_skip_is_read() -> None:
    """The bite: a slashless ``skip=`` row reaches the existence check."""
    source = 'Rule(name="x", find=None, skip=frozenset({"gone.py"}), summary="s")\n'
    assert _skip_paths(ast.parse(source)) == [(1, "gone.py")]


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
