"""Render README.md's Configuration table from the live env census and operator meaning model.

Rows are the recognized knobs; defaults come from settings fields, shared read-site literals,
and the imported deployment base URL; meanings come only from docs/operator-env-meanings.toml.
"""

from __future__ import annotations

import ast
import pathlib
import tomllib
from dataclasses import MISSING, fields

from crawlutron.config.env_reader_keys import ENV_KEY_PREFIX
from crawlutron.config.settings import CrawlerSettings
from crawlutron.deployment import DEFAULT_BASE_URL
from scripts.env_knob_walk import default_site_index
from scripts.generated_document import checker
from scripts.site.entry import run_as_program
from scripts.walk_primitives import canonical_tree, read_file_text
from utils.paths import REPO_ROOT
from utils.site_model import SiteRefusal, escape_cell

DOC = REPO_ROOT / "README.md"
#: The one line compare mode prints when the committed table is stale.
DRIFT_VERDICT = "README Configuration table differs from the generated live inventory"
#: The pinned refusal when a recognized knob has no operator meaning.
MISSING_MEANING = "a recognized knob has no operator meaning"
#: The pinned refusal when a meaning value is not non-empty text.
INVALID_MEANING = "an operator meaning must be a non-empty string"
#: The pinned refusal when the meaning model names a knob nothing recognizes.
UNKNOWN_MEANING = "an operator meaning names an unrecognized knob"
#: The pinned refusal when the tree holds no readable recognized-knob manifest.
MISSING_MANIFEST = "the tree declares no RECOGNIZED_ENV_NAMES knob names"
#: The pinned refusal when README lacks the table the generator replaces.
TABLE_HEADER_MISSING = "README.md carries no Configuration table header"
#: The pinned refusal for a default expression outside the renderable scalar/tuple shapes.
UNSUPPORTED_DEFAULT = "a knob default is not a scalar or tuple"

#: The header row the generator owns; everything above and below it is authored prose.
_TABLE_HEADER = "| Variable | Default | Meaning |"
#: The generated manifest the table's name set mirrors.
_MANIFEST = "packages/core/src/crawlutron/config/env_reader_keys.py"
#: The one operator-doc owner of every meaning cell.
_MEANINGS = "docs/operator-env-meanings.toml"
#: The prose default for the one default_factory field: RAM-derived, as today.
RAM_DERIVED = "RAM-derived (derived_global_concurrency; floor 1, bounded by the derived HTTP concurrency)"


def _recognized_names(root: pathlib.Path) -> frozenset[str]:
    """The knob names the tree's generated manifest declares, parsed from its literal set."""
    path = root / _MANIFEST
    if not path.is_file():
        raise SiteRefusal(MISSING_MANIFEST, f"{_MANIFEST} does not exist")
    tree = canonical_tree(path)
    for node in tree.body:
        if isinstance(node, ast.Assign):
            targets, value = node.targets, node.value
        elif isinstance(node, ast.AnnAssign) and node.value is not None:
            targets, value = [node.target], node.value
        else:
            continue
        if not any(
            isinstance(target, ast.Name) and target.id == "RECOGNIZED_ENV_NAMES" for target in targets
        ):
            continue
        names = frozenset(
            element.value
            for element in ast.walk(value)
            if isinstance(element, ast.Constant)
            and isinstance(element.value, str)
            and element.value.startswith(ENV_KEY_PREFIX)
        )
        if names:
            return names
    raise SiteRefusal(MISSING_MANIFEST, f"{_MANIFEST}: RECOGNIZED_ENV_NAMES holds no knob names")


def _meanings_for(root: pathlib.Path, knobs: frozenset[str]) -> dict[str, str]:
    """The operator meaning of every recognized knob, refusing gaps and dead entries."""
    path = root / _MEANINGS
    if not path.is_file():
        raise SiteRefusal(MISSING_MEANING, f"{_MEANINGS} does not exist")
    raw = tomllib.loads(read_file_text(path))
    meanings: dict[str, str] = {}
    for knob, value in raw.items():
        if not isinstance(value, str) or not value.strip():
            raise SiteRefusal(INVALID_MEANING, f"{_MEANINGS}: {knob} must be non-empty text")
        meanings[knob] = value.strip()
    missing = sorted(knobs - set(meanings))
    if missing:
        raise SiteRefusal(MISSING_MEANING, f"{_MEANINGS}: add an operator meaning for {', '.join(missing)}")
    unknown = sorted(set(meanings) - knobs)
    if unknown:
        raise SiteRefusal(UNKNOWN_MEANING, f"{_MEANINGS}: unrecognized knob(s) {', '.join(unknown)}")
    return meanings


def _field_defaults() -> dict[str, object]:
    """Every CrawlerSettings field's live default, keyed by its conventional env name."""
    defaults: dict[str, object] = {}
    for item in fields(CrawlerSettings):
        knob = f"{ENV_KEY_PREFIX}{item.name.upper()}"
        defaults[knob] = RAM_DERIVED if item.default is MISSING else item.default
    return defaults


def _default_for(knob: str, field_defaults: dict[str, object], read_defaults: dict[str, object]) -> object:
    """The live default for ``knob``: settings field, base URL import, shared read site, else unset."""
    if knob in field_defaults:
        return field_defaults[knob]
    if knob == "CRAWLUTRON_BASE_URL":
        return DEFAULT_BASE_URL
    return read_defaults.get(knob)


def _format_default(default: object) -> str:
    """Render one scalar/tuple default the way README's table shows it."""
    if default is RAM_DERIVED:
        return default
    if default is None:
        return "unset"
    if isinstance(default, bool):
        return "true" if default else "false"
    if isinstance(default, (int, float)):
        return str(default)
    if isinstance(default, str):
        return f'"{default}"' if default else '""'
    if isinstance(default, tuple):
        return ", ".join(_format_default(item) for item in default) or "unset"
    raise SiteRefusal(UNSUPPORTED_DEFAULT, f"{default!r} is not a scalar or tuple")


def _table_lines(root: pathlib.Path) -> list[str]:
    """The generated table: one row per recognized knob, in name order."""
    knobs = _recognized_names(root)
    meanings = _meanings_for(root, knobs)
    field_defaults = _field_defaults()
    read_defaults = {knob: sites[0][2] for knob, sites in default_site_index(root).items() if sites}
    lines = [_TABLE_HEADER, "| --- | --- | --- |"]
    for knob in sorted(knobs):
        default = _format_default(_default_for(knob, field_defaults, read_defaults))
        lines.append(f"| `{knob}` | {default} | {escape_cell(meanings[knob])} |")
    return lines


def render(root: pathlib.Path = REPO_ROOT) -> str:
    """``root``'s README.md with only its Configuration table replaced by the live render."""
    lines = read_file_text(root / "README.md").splitlines(keepends=True)
    try:
        start = next(index for index, line in enumerate(lines) if line.rstrip("\n") == _TABLE_HEADER)
    except StopIteration as missing:
        raise SiteRefusal(
            TABLE_HEADER_MISSING, "README.md carries no Configuration table header"
        ) from missing
    end = start + 1
    while end < len(lines) and lines[end].startswith("| "):
        end += 1
    generated = [line + "\n" for line in _table_lines(root)]
    return "".join(lines[:start] + generated + lines[end:])


main = checker(default=lambda: DOC, render=render, refusal=SiteRefusal, verdict=DRIFT_VERDICT)

run_as_program(globals())
