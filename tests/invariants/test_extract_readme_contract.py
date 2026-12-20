"""The extract README limits and flags tables derive from live declarations.

Both tables are checked in both directions, so neither side can drift alone.
"""

from __future__ import annotations

import ast
import re
from collections.abc import Mapping
from dataclasses import Field, fields
from pathlib import Path

import crawlutron_extract
from crawlutron_extract.limits import ExtractLimits
from tests._walk_primitives import discovered_files, lineno

_PACKAGE = Path(crawlutron_extract.__file__).resolve().parent
_README = _PACKAGE.parents[1] / "README.md"
_LIMITS_HEADING = "## Limits and defaults"
_FLAGS_HEADING = "## Flags vocabulary"
_FLAG_CONSTANT_SUFFIX = "_FLAG"
_REFUSAL_SUFFIX = "Refused"
_PLACEHOLDER = re.compile(r"<[^<>]+>")
_SEPARATOR_CELL = re.compile(r"^:?-{3,}:?$")
_CELL_SPLIT = "|"
_PLANTED_LIMIT_ROW = "| Limit | Default | Meaning |\n|---|---|---|\n| `max_byte_hog` | 1 | phantom |"
_PLANTED_FLAG_ROW = "| Flag | Meaning |\n|---|---|\n| `pdf_ghost_flag` | phantom |"


def _read(path: Path) -> str:
    """Read a tracked document through the shared filesystem door."""
    found = discovered_files(path.parent, path.name, include_content=True)
    assert isinstance(found, Mapping) and path in found, f"{path.name}: document is missing"
    return found[path]


def _table_rows(text: str, heading: str) -> list[tuple[str, ...]] | None:
    """Cells of the first markdown table under ``heading``; None when absent."""
    lines = text.splitlines()
    start = next((number for number, raw in enumerate(lines) if raw.startswith(heading)), None)
    if start is None:
        return None
    rows: list[tuple[str, ...]] = []
    for raw in lines[start + 1 :]:
        if raw.startswith("#"):
            break
        if not raw.lstrip().startswith(_CELL_SPLIT):
            continue
        cells = raw.strip().strip(_CELL_SPLIT).split(_CELL_SPLIT)
        rows.append(tuple(cell.strip().strip("`") for cell in cells))
    body = [row for row in rows if not all(_SEPARATOR_CELL.match(cell) for cell in row)]
    return body[1:] if body else body


def _size_default(field: Field[object]) -> int | None:
    """One limit's default: its int when it is a size cap, ``None`` for deadline.

    ``deadline`` holds a monotonic instant, not a size, so it carries no numeric
    table row; every other field must stay an int.
    """
    default = field.default
    if default is None:
        assert field.name == "deadline", f"{field.name}: a non-int limit must be the deadline"
        return None
    assert isinstance(default, int), f"{field.name}: limit default is not an int"
    return default


def _declared_limits() -> dict[str, int]:
    """The live ``ExtractLimits`` size caps, keyed by field name."""
    declared: dict[str, int] = {}
    for field in fields(ExtractLimits):
        size = _size_default(field)
        if size is not None:
            declared[field.name] = size
    return declared


def _limit_offenders(text: str) -> list[str]:
    """Every limit row that disagrees with the live dataclass, in either direction."""
    declared = _declared_limits()
    rows = [row for row in _table_rows(text, _LIMITS_HEADING) or () if len(row) == 3]
    if not rows:
        return ["packages/extract/README.md: limits table is missing"]
    documented = {row[0]: row[1] for row in rows}
    offenders = [
        f"packages/extract/README.md: {name} is declared {value:,} but documented {documented.get(name)!r}"
        for name, value in declared.items()
        if documented.get(name) != f"{value:,}"
    ]
    offenders.extend(
        f"packages/extract/README.md: documents limit {name!r}, which ExtractLimits does not declare"
        for name in documented
        if name not in declared
    )
    offenders.extend(
        f"packages/extract/README.md: {row[0]} limit row carries no meaning" for row in rows if not row[2]
    )
    return offenders


def _string_constants(node: ast.expr | None) -> list[str]:
    """String literals inside a flag list (including ``a or [b]`` forms)."""
    if node is None:
        return []
    if isinstance(node, ast.Constant) and isinstance(node.value, str):
        return [node.value]
    if isinstance(node, ast.List):
        return [value for item in node.elts for value in _string_constants(item)]
    if isinstance(node, ast.BoolOp):
        return [value for item in node.values for value in _string_constants(item)]
    return []


def _dynamic_flag(node: ast.expr | None) -> str | None:
    """A flag built by an f-string, rendered as a ``<placeholder>`` pattern."""
    if not isinstance(node, ast.JoinedStr):
        return None
    parts = [
        value.value if isinstance(value, ast.Constant) and isinstance(value.value, str) else "<...>"
        for value in node.values
    ]
    return "".join(parts)


def _flag_values(node: ast.AST) -> list[ast.expr]:
    """The expressions one AST node writes into a result's flag list."""
    values: list[ast.expr] = []
    if isinstance(node, ast.Call):
        func = node.func
        if isinstance(func, ast.Attribute) and isinstance(func.value, ast.Name):
            if func.value.id == "flags" and func.attr in ("append", "extend"):
                values.extend(node.args)
        if isinstance(func, ast.Name):
            if func.id in ("_empty_result", "empty_result") and len(node.args) > 1:
                values.append(node.args[1])
            if func.id == "Extraction":
                values.extend(keyword.value for keyword in node.keywords if keyword.arg == "flags")
        for keyword in node.keywords:
            if keyword.arg in ("flag", "flags"):
                values.append(keyword.value)
    if isinstance(node, ast.Dict):
        pairs = zip(node.keys, node.values, strict=False)
        values.extend(value for key, value in pairs if _string_constants(key) == ["quality_flags"])
    return values


def _flag_literals(node: ast.AST) -> list[str]:
    """Flag literals one AST node declares directly; f-string shapes become patterns."""
    found: list[str] = []
    for value in _flag_values(node):
        found.extend(_string_constants(value))
        dynamic = _dynamic_flag(value)
        found.extend([dynamic] if dynamic is not None else [])
        if isinstance(value, ast.BinOp):
            found.extend(_string_constants(value.right))
    return found


def _refusal_classes(node: ast.AST) -> dict[str, str]:
    """``except <Class> as <name>`` handlers, mapped from the bound variable name."""
    return {
        handler.name: handler.type.id
        for handler in ast.walk(node)
        if isinstance(handler, ast.ExceptHandler)
        and isinstance(handler.type, ast.Name)
        and handler.name is not None
    }


def _stringified_flag_vars(node: ast.AST) -> set[str]:
    """Exception variables whose ``str()`` reaches a flag list: those messages are flags."""
    names: set[str] = set()
    for child in ast.walk(node):
        for value in _flag_values(child):
            for sub in ast.walk(value):
                if isinstance(sub, ast.Call) and isinstance(sub.func, ast.Name) and sub.func.id == "str":
                    names.update(arg.id for arg in sub.args if isinstance(arg, ast.Name))
    return names


def _module_flags(tree: ast.Module, name: str) -> dict[str, str]:
    """Flag vocabulary one module declares, mapped to the site that declares it."""
    refusal_vars = _refusal_classes(tree)
    flag_classes = {refusal_vars[var] for var in _stringified_flag_vars(tree) if var in refusal_vars}
    declared: dict[str, str] = {}
    for node in tree.body:
        if not isinstance(node, ast.Assign) or len(node.targets) != 1:
            continue
        target = node.targets[0]
        if not isinstance(target, ast.Name) or not target.id.endswith(_FLAG_CONSTANT_SUFFIX):
            continue
        for value in _string_constants(node.value):
            declared.setdefault(value, f"{name}:{node.lineno}")
    for child in ast.walk(tree):
        for value in _flag_literals(child):
            declared.setdefault(value, f"{name}:{lineno(child)}")
        if isinstance(child, ast.Raise) and isinstance(child.exc, ast.Call):
            callee = child.exc.func
            if (
                isinstance(callee, ast.Name)
                and callee.id.endswith(_REFUSAL_SUFFIX)
                and callee.id in flag_classes
                and child.exc.args
            ):
                for value in _string_constants(child.exc.args[0]):
                    declared.setdefault(value, f"{name}:{lineno(child)}")
    return declared


def _declared_flags(root: Path = _PACKAGE) -> dict[str, str]:
    """Flag vocabulary every extract module declares; empty means the scan went blind."""
    sources = {path.name: text for path, text in discovered_files(root, "*.py", include_content=True).items()}
    return _declared_flags_from(sources)


def _declared_flags_from(sources: dict[str, str]) -> dict[str, str]:
    """Flag vocabulary of a ``{module name: source}`` map, for planted-probe checks."""
    declared: dict[str, str] = {}
    for name, source in sorted(sources.items()):
        declared |= _module_flags(ast.parse(source, filename=name), name)
    return declared


def _signature(flag: str) -> tuple[str, ...]:
    """A flag split on placeholder spans; patterns and rows compare structurally."""
    return tuple(_PLACEHOLDER.split(flag))


def _flag_offenders(text: str, declared: dict[str, str]) -> list[str]:
    """Every flag row that disagrees with the declared vocabulary, either way."""
    pairs = [(row[0], row[1]) for row in _table_rows(text, _FLAGS_HEADING) or () if len(row) >= 2]
    if not pairs:
        return ["packages/extract/README.md: flags table is missing"]
    documented = dict(pairs)
    required = {_signature(flag) for flag in declared}
    stated = {_signature(flag) for flag in documented}
    offenders = [
        f"packages/extract/README.md: flag {flag!r} is emitted at {declared[flag]} but not documented"
        for flag in declared
        if _signature(flag) not in stated
    ]
    offenders.extend(
        f"packages/extract/README.md: documents flag {flag!r}, which no declaration emits"
        for flag in documented
        if _signature(flag) not in required
    )
    offenders.extend(
        f"packages/extract/README.md: {flag} flag row carries no meaning"
        for flag, meaning in documented.items()
        if not meaning
    )
    return offenders


def test_extract_readme_limits_match_the_declared_dataclass():
    assert not (failures := _limit_offenders(_read(_README))), "; ".join(failures)


def test_extract_limits_gate_bites_a_stale_default():
    stale = _read(_README).replace("| `max_pdf_pages` | 1,000 |", "| `max_pdf_pages` | 500 |", 1)
    planted = "max_pdf_pages is declared 1,000 but documented '500'"
    assert any(planted in hit for hit in _limit_offenders(stale))


def test_extract_limits_gate_bites_a_missing_row():
    stale = "\n".join(
        raw for raw in _read(_README).splitlines() if not raw.startswith("| `max_pdf_inflated_bytes`")
    )
    assert any("max_pdf_inflated_bytes is declared" in hit for hit in _limit_offenders(stale))


def test_extract_limits_gate_bites_an_undeclared_row():
    heading = "## Limits and defaults"
    stale = _read(_README).replace(heading, f"{heading}\n\n{_PLANTED_LIMIT_ROW}", 1)
    assert any("documents limit 'max_byte_hog'" in hit for hit in _limit_offenders(stale))


def test_extract_readme_flags_match_the_declared_vocabulary():
    declared = _declared_flags()
    assert len(declared) > 20, "the flag scan found almost nothing; it went blind"
    assert not (failures := _flag_offenders(_read(_README), declared)), "; ".join(failures)


def test_extract_flags_gate_bites_an_undocumented_code_flag():
    planted = 'def _f(flags):\n    flags.append("pdf_ghost_flag")\n'
    declared = _declared_flags_from({"planted.py": planted})
    assert declared == {"pdf_ghost_flag": "planted.py:2"}, declared
    assert any("pdf_ghost_flag" in hit for hit in _flag_offenders(_read(_README), declared))


def test_extract_flags_gate_bites_a_documented_phantom():
    heading = "## Flags vocabulary"
    stale = _read(_README).replace(heading, f"{heading}\n\n{_PLANTED_FLAG_ROW}", 1)
    assert any("documents flag 'pdf_ghost_flag'" in hit for hit in _flag_offenders(stale, _declared_flags()))


def test_extract_flags_gate_bites_a_drifted_placeholder_suffix():
    stale = _read(_README).replace("`<container>_unsupported`", "`<container>_refused`", 1)
    assert any("_unsupported" in hit for hit in _flag_offenders(stale, _declared_flags()))


def test_extract_flags_gate_reads_the_refusal_that_reaches_a_flag_list():
    source = (
        "class _PlantedRefused(Exception):\n"
        "    pass\n\n\n"
        "class PlainRefused(Exception):\n"
        "    pass\n\n\n"
        "def _refuse(flags):\n"
        "    try:\n"
        "        raise _PlantedRefused('planted_cap_refused')\n"
        "    except _PlantedRefused as refusal:\n"
        "        flags.append(str(refusal))\n"
        "    raise PlainRefused('plain_diagnostic')\n"
    )
    declared = _declared_flags_from({"refusals.py": source})
    assert "planted_cap_refused" in declared, declared
    assert "plain_diagnostic" not in declared, declared


def test_every_extract_module_is_scanned():
    modules = sorted(discovered_files(_PACKAGE, "*.py"))
    assert modules, "the extract package has no modules; the scan would green vacuously"
    for path in modules:
        ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
