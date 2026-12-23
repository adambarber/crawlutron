"""Generate README.md's Configuration table from the live env census.

Rows are RECOGNIZED_ENV_NAMES; defaults come from CrawlerSettings fields and get_env_* literals;
CRAWLUTRON_GLOBAL_CONCURRENCY stays RAM-derived; --render rewrites only the table.
"""

from __future__ import annotations

import ast
import inspect
import operator
import pathlib
from dataclasses import MISSING, fields
from functools import lru_cache

from crawlutron.config.env_reader_keys import ENV_KEY_PREFIX, RECOGNIZED_ENV_NAMES
from crawlutron.config.settings import CrawlerSettings
from scripts.generated_document import checker
from scripts.site.entry import run_as_program
from scripts.walk_primitives import canonical_tree, discovered_files, read_file_text
from utils.paths import APP_ROOTS, REPO_ROOT
from utils.site_model import SiteRefusal, escape_cell

DOC = REPO_ROOT / "README.md"
#: The pinned message the drift gate prints when the committed table is stale.
DRIFT_VERDICT = "README Configuration table differs from the generated live inventory"

#: The header row the generator owns; everything above and below it is authored prose.
_TABLE_HEADER = "| Variable | Default | Meaning |"

#: The env faces the reader chokepoint exposes; only their default literals count.
_ENV_READERS = ("get_env_int", "get_env_float", "get_env_text")

#: Constant arithmetic the literal evaluator understands (``1 * 1024 * 1024 * 1024``).
_ARITH = {
    ast.Add: operator.add,
    ast.Sub: operator.sub,
    ast.Mult: operator.mul,
    ast.FloorDiv: operator.floordiv,
    ast.Mod: operator.mod,
}

#: The prose default for the one default_factory field: RAM-derived, as today.
RAM_DERIVED = "RAM-derived (derived_global_concurrency; floor 1, bounded by the derived HTTP concurrency)"


def _literal(node: ast.expr) -> object:
    """The value of a literal default expression: constants and constant arithmetic."""
    if isinstance(node, ast.Constant):
        return node.value
    if isinstance(node, ast.UnaryOp) and isinstance(node.op, ast.USub):
        value = _literal(node.operand)
        if isinstance(value, (int, float)):
            return -value
    if isinstance(node, ast.BinOp) and isinstance(node.op, tuple(_ARITH)):
        left, right = _literal(node.left), _literal(node.right)
        if isinstance(left, (int, float)) and isinstance(right, (int, float)):
            return _ARITH[type(node.op)](left, right)
    return None


def _comments_above(lines: list[str], lineno: int) -> str:
    """The contiguous comment block directly above the 1-based ``lineno``."""
    collected: list[str] = []
    index = lineno - 2
    while index >= 0:
        stripped = lines[index].strip()
        if stripped.startswith("#"):
            collected.append(stripped[1:].strip())
            index -= 1
        else:
            break
    return " ".join(reversed(collected))


def _field_defaults() -> dict[str, object]:
    """Every ``CrawlerSettings`` field's live default, keyed by settings field name."""
    return {field.name: field.default for field in fields(CrawlerSettings)}


def _field_meanings() -> dict[str, str]:
    """The comment block attached to each field, keyed by env name."""
    source = inspect.getfile(CrawlerSettings)
    lines = read_file_text(pathlib.Path(source)).splitlines()
    tree = ast.parse("\n".join(lines), filename=source)
    meanings: dict[str, str] = {}
    for node in ast.iter_child_nodes(tree):
        if not isinstance(node, ast.ClassDef) or node.name != "CrawlerSettings":
            continue
        for item in node.body:
            if not isinstance(item, ast.AnnAssign) or not isinstance(item.target, ast.Name):
                continue
            knob = f"{ENV_KEY_PREFIX}{item.target.id.upper()}"
            meanings[knob] = "" if item.lineno <= 1 else _comments_above(lines, item.lineno)
    return meanings


def _module_constants(tree: ast.Module) -> dict[str, object]:
    """Module-level ``NAME = <literal>`` bindings, evaluated literally."""
    constants: dict[str, object] = {}
    for node in tree.body:
        if isinstance(node, ast.Assign) and len(node.targets) == 1 and isinstance(node.targets[0], ast.Name):
            value = _literal(node.value)
            if value is not None:
                constants[node.targets[0].id] = value
    return constants


def _env_read_site(node: ast.AST, constants: dict[str, object]) -> tuple[str, int, object] | None:
    """``(knob, line, default literal)`` at one get_env_* call, or None."""
    if not isinstance(node, ast.Call):
        return None
    func = node.func
    if not isinstance(func, ast.Name) or func.id not in _ENV_READERS:
        return None
    if not node.args:
        return None
    knob_arg = node.args[0]
    if not isinstance(knob_arg, ast.Constant) or not isinstance(knob_arg.value, str):
        return None
    knob = knob_arg.value
    if not knob.startswith(ENV_KEY_PREFIX):
        return None
    default_node = node.args[1] if len(node.args) > 1 else None
    default = _literal(default_node) if default_node is not None else None
    if default is None and isinstance(default_node, ast.Name):
        default = constants.get(default_node.id)
    return knob, node.lineno, default


def _read_site_defaults() -> dict[str, tuple[pathlib.Path, int, object]]:
    """Every knob's first read site whose default literal is expressible."""
    sites: dict[str, tuple[pathlib.Path, int, object]] = {}
    for root in APP_ROOTS:
        for path in discovered_files(root, "*.py"):
            tree = canonical_tree(path)
            constants = _module_constants(tree)
            for node in ast.walk(tree):
                site = _env_read_site(node, constants)
                if site is None or site[2] is None:
                    continue
                knob = site[0]
                if knob not in sites:
                    sites[knob] = (path, site[1], site[2])
    return sites


def _is_service_port_assignment(node: ast.Assign) -> bool:
    """True when ``node`` is the ``_SERVICE_PORT = 8765`` module-level assignment."""
    targets = node.targets
    return len(targets) == 1 and isinstance(targets[0], ast.Name) and targets[0].id == "_SERVICE_PORT"


def _service_port() -> int:
    """The port ``crawlutron.deployment.DEFAULT_BASE_URL`` is built from."""
    tree = canonical_tree(REPO_ROOT / "packages/core/src/crawlutron/deployment.py")
    for node in ast.iter_child_nodes(tree):
        if isinstance(node, ast.Assign) and _is_service_port_assignment(node):
            value = _literal(node.value)
            if isinstance(value, int) and not isinstance(value, bool):
                return value
    raise SiteRefusal(
        DRIFT_VERDICT, "packages/core/src/crawlutron/deployment.py holds no _SERVICE_PORT constant"
    )


@lru_cache(maxsize=1)
def _cached_field_defaults() -> dict[str, object]:
    """Every CrawlerSettings field's live default, computed once per process."""
    return _field_defaults()


@lru_cache(maxsize=1)
def _cached_field_names() -> frozenset[str]:
    """The settings field names that carry a knob, computed once per process."""
    return frozenset(_cached_field_defaults())


@lru_cache(maxsize=1)
def _cached_field_meanings() -> dict[str, str]:
    """The comment block attached to each settings field, computed once per process."""
    return _field_meanings()


@lru_cache(maxsize=1)
def _cached_read_sites() -> dict[str, tuple[pathlib.Path, int, object]]:
    """Every knob's first read site with an expressible default, computed once per process."""
    return _read_site_defaults()


def _default_for(knob: str) -> object:
    """The live default for ``knob``: settings field, then read-site literal, else unset."""
    field_name = knob[len(ENV_KEY_PREFIX) :].lower()
    if field_name in _cached_field_names():
        value = _cached_field_defaults()[field_name]
        if value is MISSING:
            return RAM_DERIVED
        return value
    site = _cached_read_sites().get(knob)
    if site is not None:
        return site[2]
    if knob == "CRAWLUTRON_BASE_URL":
        return f"http://127.0.0.1:{_service_port()}"
    return None


def _format_default(default: object) -> str:
    """Render one default the way README's table shows it."""
    if default is RAM_DERIVED:
        return default
    if default is None:
        return "unset"
    if isinstance(default, bool):
        return "true" if default else "false"
    if isinstance(default, int):
        return str(default)
    if isinstance(default, float):
        return str(default)
    if isinstance(default, str):
        return f'"{default}"' if default else '""'
    if isinstance(default, tuple):
        return ", ".join(_format_default(item) for item in default) or "unset"
    return str(default)


def _meaning_for(knob: str) -> str:
    """The table's meaning cell: a live comment where one is attached, else derived."""
    field_name = knob[len(ENV_KEY_PREFIX) :].lower()
    if field_name in _cached_field_names():
        comment = _cached_field_meanings().get(knob, "")
        if comment:
            return comment
    site = _cached_read_sites().get(knob)
    if site is not None:
        path, lineno, _default = site
        lines = read_file_text(path).splitlines()
        comment = _comments_above(lines, lineno)
        if comment:
            return comment
    return field_name.replace("_", " ").title()


def _table_lines() -> list[str]:
    """The generated table: one row per recognized knob, in name order."""
    lines = [_TABLE_HEADER, "| --- | --- | --- |"]
    for knob in sorted(RECOGNIZED_ENV_NAMES):
        default = _format_default(_default_for(knob))
        lines.append(f"| `{knob}` | {default} | {escape_cell(_meaning_for(knob))} |")
    return lines


def render() -> str:
    """README.md with only its Configuration table replaced by the live render."""
    lines = read_file_text(DOC).splitlines(keepends=True)
    try:
        start = next(index for index, line in enumerate(lines) if line.rstrip("\n") == _TABLE_HEADER)
    except StopIteration as missing:
        raise SiteRefusal(DRIFT_VERDICT, "README.md carries no Configuration table header") from missing
    end = start + 1
    while end < len(lines) and lines[end].startswith("| "):
        end += 1
    generated = [line + "\n" for line in _table_lines()]
    return "".join(lines[:start] + generated + lines[end:])


main = checker(default=lambda: DOC, render=render, refusal=SiteRefusal, verdict=DRIFT_VERDICT)

run_as_program(globals())
