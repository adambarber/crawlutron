"""Render the safety property inventory from its tracked model, refusing a claim it cannot check.

Every cited path is resolved against the live tree and every status must use the page's own
vocabulary; prose blocks are authored, and only the tables are model-driven.
"""

from __future__ import annotations

import pathlib
import re
import tomllib
from collections.abc import Mapping
from functools import cache

from scripts.generated_document import checker
from scripts.git_files import tracked_paths
from scripts.site.entry import run_as_program
from scripts.walk_primitives import files_on_disk, read_file_text
from utils.paths import REPO_ROOT
from utils.site_model import (
    InventoryRefusal,
    Prose,
    Table,
    escape_cell,
    missing_keys,
    require_text,
    unknown_keys,
)

MODEL = "docs/property-inventory.toml"
DOCUMENT = "docs/property-inventory.md"
DOC = REPO_ROOT / DOCUMENT
DRIFT_VERDICT = "differs from generated live inventory"
UNKNOWN_BLOCK = "the inventory model declares a block kind it does not know"
UNKNOWN_FIELD = "an inventory block or row declares an unknown key"
MISSING_FIELD = "an inventory block or row omits a required key"
DUPLICATE_ID = "the inventory model reuses one property identifier"
UNKNOWN_STATUS = "a property status is not in the inventory's own vocabulary"
DEAD_PATH = "a property row cites a path the tree does not hold"
COLUMNS = ("#", "Property (stated as a rule)", "Owner", "Seam", "Gate", "Status")
FIELDS = ("id", "rule", "owner", "seam", "gate", "status")
STATUSES = frozenset({"GATED", "PARTIAL", "UNGATED", "ENFORCED"})
ROOTS = ("packages/", "apps/", "tests/", "scripts/", "docs/", "utils/")


def _known_keys(raw: Mapping[str, object], allowed: tuple[str, ...], where: str) -> None:
    unknown = unknown_keys(raw, allowed)
    if unknown:
        raise InventoryRefusal(UNKNOWN_FIELD, f"{where}: remove unknown key(s) {unknown}")
    missing = missing_keys(raw, allowed)
    if missing:
        raise InventoryRefusal(MISSING_FIELD, f"{where}: add the missing key(s) {missing}")


def _text(raw: Mapping[str, object], key: str, where: str) -> str:
    return require_text(raw, key, where, InventoryRefusal)


CITATION_EXTENSIONS = ("py", "md", "toml", "json", "yml", "yaml", "sh", "txt")
_BARE_CITATION = re.compile(rf"^[\w.-]+\.(?:{'|'.join(CITATION_EXTENSIONS)})$")


def _cited_paths(cell: str, root: pathlib.Path) -> list[str]:
    """Every path a cell cites: a full path as written, a bare filename via the tracked index.

    A bare name the index does not hold comes back as itself, so the tree check refuses it:
    a citation nobody can open is dead whether or not it carries a directory.
    """
    cited: list[str] = []
    names = _tracked_names(root)
    for span in cell.split("`")[1::2]:
        token = span.split("::")[0].split(":")[0].strip()
        if "/" in token and token.startswith(ROOTS):
            cited.append(token)
        elif "/" not in token and _BARE_CITATION.match(token):
            cited.append(names.get(token, token))
    return cited


@cache
def _tracked_names(root: pathlib.Path) -> dict[str, str]:
    """Every tracked file's basename -> its repo-relative path, for a bare-name citation."""
    return {name.rsplit("/", 1)[-1]: name for name in tracked_paths(root)}


def _reaches_tree(root: pathlib.Path, token: str) -> bool:
    """Whether a cited path, or a wildcard over it, exists in the tree the page describes."""
    if "*" in token:
        parent, name = token.rsplit("/", 1)
        return bool(files_on_disk(root / parent, name))
    return (root / token).exists()


def _property_row(raw: Mapping[str, object], where: str, root: pathlib.Path) -> dict[str, str]:
    """One validated property row, with every cited path resolved against the tree."""
    _known_keys(raw, FIELDS, where)
    row = {key: _text(raw, key, where) for key in FIELDS}
    verdict = row["status"].split()[0].strip("`,")
    if verdict not in STATUSES:
        raise InventoryRefusal(
            UNKNOWN_STATUS, f"{where}: status {row['status']!r} must start with one of {sorted(STATUSES)}"
        )
    for cell in row.values():
        for token in _cited_paths(cell, root):
            if not _reaches_tree(root, token):
                raise InventoryRefusal(
                    DEAD_PATH, f"{where}: {token} does not exist; correct the citation or retire the row"
                )
    return row


def blocks(root: pathlib.Path = REPO_ROOT) -> tuple[Prose | Table, ...]:
    """The page as ordered blocks: authored prose verbatim, tables rendered from their rows."""
    raw = tomllib.loads(read_file_text(root / MODEL))
    declared = raw.get("block")
    if not isinstance(declared, list) or not declared:
        raise InventoryRefusal(MISSING_FIELD, f"{MODEL}: declare at least one [[block]]")
    seen: set[str] = set()
    resolved: list[Prose | Table] = []
    for index, item in enumerate(declared, start=1):
        where = f"{MODEL} block {index}"
        if not isinstance(item, Mapping):
            raise InventoryRefusal(MISSING_FIELD, f"{where}: a block must be a table")
        kind = item.get("kind")
        if kind == "prose":
            _known_keys(item, ("kind", "text"), where)
            resolved.append(Prose(_text(item, "text", where)))
        elif kind == "table":
            _known_keys(item, ("kind", "property"), where)
            rows = item["property"]
            if not isinstance(rows, list) or not rows:
                raise InventoryRefusal(MISSING_FIELD, f"{where}: declare at least one [[block.property]] row")
            checked = [
                _property_row(row, f"{where} row {number}", root) for number, row in enumerate(rows, 1)
            ]
            for row in checked:
                if row["id"] in seen:
                    raise InventoryRefusal(DUPLICATE_ID, f"{where}: {row['id']} is already declared")
                seen.add(row["id"])
            resolved.append(Table(tuple(checked)))
        else:
            raise InventoryRefusal(UNKNOWN_BLOCK, f"{where}: use kind = 'prose' or kind = 'table'")
    return tuple(resolved)


def _cell(value: str) -> str:
    """One table cell, escaped by the one helper every table on the site uses."""
    return escape_cell(value)


def _table(rows: tuple[dict[str, str], ...]) -> str:
    """One markdown table: the schema's header, then every row in model order."""
    lines = ["| " + " | ".join(COLUMNS) + " |", "|" + "---|" * len(COLUMNS)]
    lines.extend("| " + " | ".join(_cell(row[field]) for field in FIELDS) + " |" for row in rows)
    return "\n".join(lines)


def render(root: pathlib.Path = REPO_ROOT) -> str:
    """The whole inventory: authored blocks verbatim, table blocks rendered from their rows."""
    parts = [block.text if isinstance(block, Prose) else _table(block.rows) for block in blocks(root)]
    return "\n\n".join(parts) + "\n"


main = checker(default=lambda: DOC, render=render, refusal=InventoryRefusal, verdict=DRIFT_VERDICT)


run_as_program(globals())
