"""Run each documented repair generator on copies, never against the live tree.

A generator writes its document when the block is stale, so an unguarded
compare-mode run can repair the very files the drift gates read.
"""

from __future__ import annotations

import contextlib
import importlib
import io
import os
import pathlib
import re
from collections.abc import Callable
from functools import partial
from typing import NamedTuple

from tests._walk_primitives import read_file_text
from tests.chokepoint_paths import REPO_ROOT

_CRASH_MARKERS = ("Traceback", "ModuleNotFoundError", "ImportError", "AttributeError")


class _RepairCase(NamedTuple):
    """One documented repair command and the inputs its verb must distinguish."""

    module: str
    document: str
    verdict: str
    stale: Callable[[str], str]
    rejected: Callable[[str], str]


def _gate_exemptions_stale(text: str) -> str:
    """A hand-typed row the inventory render cannot produce."""
    return text + "\n| `ghost-rule` | `ghost.py` | skip (path-keyed) | hand-typed row |\n"


def _ssrf_index_stale(text: str) -> str:
    """A mangled index row: the citations resolve, so compare mode must see the index drift."""
    return text.replace("| `classify` |", "| `classifx` |", 1)


def _env_knob_stale(text: str) -> str:
    """A hand-added knob name inside the set body, so the planted copy is still valid Python."""
    return text.replace("    {\n", '    {\n        "CRAWLUTRON_GHOST_KNOB",\n', 1)


def _readme_table_stale(text: str) -> str:
    """A hand-edited Configuration row the table render drops, so compare mode names the drift."""
    lines = text.splitlines(keepends=True)
    index = next(index for index, line in enumerate(lines) if line.startswith("| `CRAWLUTRON_"))
    lines[index] = "| `CRAWLUTRON_HAND_WRITTEN` | hand-written. | hand-written. |\n"
    return "".join(lines)


def _labeler_stale(text: str) -> str:
    """A dropped comment line the render restores."""
    return text + "# a hand edit the render drops\n"


def _labeler_rejected(text: str) -> str:
    """A hand-written regex where the render owns the line."""
    return text.replace("- '/(?:", "- '/(?:hand|", 1)


def _harness_map_stale(text: str) -> str:
    """A row the tree no longer holds: the render drops it, compare mode names the drift."""
    return text + "\n| `_long_gone_doubles` | a module nobody owns |\n"


def _harness_map_rejected(text: str) -> str:
    """A vanished module's row deleted by hand; the render still holds it."""
    return "\n".join(line for line in text.splitlines() if "`_assertions`" not in line)


def _inventory_stale(text: str) -> str:
    """A hand-typed property row the model has no record of."""
    return text + "\n| Z1 | a rule the model never declared | `nowhere.py` | none | none | `GATED` |\n"


def _inventory_rejected(text: str) -> str:
    """A changed status cell: the model, not the page, is the owner of that value."""
    return text.replace("| `UNGATED` |", "| `GATED` |", 1)


# Verdicts are pinned literals, never the generators' own constants: reading the text
# the module prints would compare the artifact against itself and could never red.
def _module_graph_stale(text: str) -> str:
    """An edge the live import graph no longer has; the render drops it, compare names it."""
    return text.replace("```mermaid\n", "```mermaid\n  scripts_gone --> nothing\n", 1)


def _module_graph_rejected(text: str) -> str:
    """A declared import edge deleted by hand; the render still holds it."""
    lines = [line for line in text.splitlines() if "-->" in line]
    assert lines, "the diagram's shape changed; re-derive this row"
    return text.replace(lines[0] + "\n", "", 1)


def _policy_roster_stale(text: str) -> str:
    """A hand-edited key row the loader's walk cannot produce."""
    return text.replace("| `hosts` | `allowed` |", "| `hosts` | `ghost` |", 1)


def _ledger_stale(text: str) -> str:
    """A hand-typed census; the derived one disagrees, so compare mode names the drift."""
    return re.sub(
        r"# \d+ tracked markdown documents: \d+ published, \d+ internal\.",
        "# 1 tracked markdown document",
        text,
        count=1,
    )


def _ledger_rejected(text: str) -> str:
    """A row naming a document nobody holds; the derived census cannot agree with it either."""
    return text + '\n[[document]]\npath = "docs/vanished-in-a-rejected-copy.md"\nstatus = "internal"\n'


GENERATORS: tuple[_RepairCase, ...] = (
    _RepairCase(
        "scripts.gen_gate_exemptions",
        "docs/gate-exemption-live.md",
        "committed doc differs from generated live inventory",
        _gate_exemptions_stale,
        _gate_exemptions_stale,
    ),
    _RepairCase(
        "scripts.gen_ssrf_symbol_index",
        "docs/architecture-ssrf.md",
        "symbol index does not resolve against the live tree",
        _ssrf_index_stale,
        _ssrf_index_stale,
    ),
    _RepairCase(
        "scripts.env_knob_walk",
        "packages/core/src/crawlutron/config/env_reader_keys.py",
        "committed manifest differs from the generated reader walk",
        _env_knob_stale,
        _env_knob_stale,
    ),
    _RepairCase(
        "scripts.site.env_knob_table",
        "README.md",
        "README Configuration table differs from the generated live inventory",
        _readme_table_stale,
        _readme_table_stale,
    ),
    _RepairCase(
        "scripts.labels",
        ".github/labeler.yml",
        "differs from the manifest render",
        _labeler_stale,
        _labeler_rejected,
    ),
    _RepairCase(
        "scripts.site.test_harness_map",
        "docs/test-harness-map.md",
        "differs from generated live inventory",
        _harness_map_stale,
        _harness_map_rejected,
    ),
    _RepairCase(
        "scripts.policy_file_roster",
        "docs/policy-file.md",
        "differs from generated live inventory",
        _policy_roster_stale,
        _policy_roster_stale,
    ),
    _RepairCase(
        "scripts.site.property_inventory",
        "docs/property-inventory.md",
        "differs from generated live inventory",
        _inventory_stale,
        _inventory_rejected,
    ),
    _RepairCase(
        "scripts.module_graph",
        "docs/module-graph.md",
        "differs from generated live inventory",
        _module_graph_stale,
        _module_graph_rejected,
    ),
    _RepairCase(
        "scripts.site.placement",
        "docs/retirement-ledger.toml",
        "the ledger names a document the tree does not hold",
        _ledger_stale,
        _ledger_rejected,
    ),
)


def verdict_for(document: str) -> str:
    """The one drift verdict the generator owning ``document`` prints."""
    return next(case.verdict for case in GENERATORS if case.document == document)


def isolated_document(
    tmp_path: pathlib.Path, document: str, edit: Callable[[str], str] | None = None
) -> pathlib.Path:
    """Write ``document``'s text, or ``edit(text)``, outside the repo, and age its stamp."""
    target = tmp_path / pathlib.Path(document).name
    text = read_file_text(REPO_ROOT / document)
    target.write_text(edit(text) if edit is not None else text, encoding="utf-8")
    os.utime(target, (0, 0))
    return target


def _signature(path: pathlib.Path) -> tuple[int, int, int] | None:
    """A write shows up as a new mtime, size or inode, so a same-content rewrite cannot hide."""
    if not path.exists():
        return None
    stats = path.stat()
    return (stats.st_mtime_ns, stats.st_size, stats.st_ino)


def _run_captured(module: str, argv: list[str], *, document: pathlib.Path | None = None) -> tuple[int, str]:
    captured = io.StringIO()
    with contextlib.redirect_stdout(captured), contextlib.redirect_stderr(captured):
        entry = importlib.import_module(module).main
        status = entry(argv, document=document) if document is not None else entry(argv)
    return status, captured.getvalue()


def run_generator(module: str, document: pathlib.Path, argv: list[str]) -> tuple[int, str]:
    """Run one generator's ``main`` against ``document``, returning its status and output."""
    return _run_captured(module, argv, document=document)


def run_default(module: str, argv: list[str]) -> tuple[int, str]:
    """Run a generator's CLI with no document argument, the way the shell entry point does."""
    return _run_captured(module, argv)


def generator_offenders(
    module: str, entry: Callable[[list[str]], int], document: str, path: pathlib.Path, verdict: str
) -> list[str]:
    """Run one generator in compare mode: a crash, a lost verdict, or a write is an offender."""
    before = _signature(path)
    offenders: list[str] = []
    captured = io.StringIO()
    try:
        with contextlib.redirect_stdout(captured), contextlib.redirect_stderr(captured):
            status = entry([])
    except SystemExit as stop:
        status = stop.code if isinstance(stop.code, int) else 1
    except Exception as error:
        status = None
        offenders.append(f"-m {module}: crash - {type(error).__name__}: {error}")
    if status is not None:
        text = captured.getvalue()
        reported = verdict in text
        if status and not reported:
            crashed = any(marker in text for marker in _CRASH_MARKERS)
            kind = "crash" if crashed else "non-zero exit without its drift verdict"
            detail = text.splitlines()[0] if text else f"silent, status {status}"
            offenders.append(f"-m {module}: {kind} - {detail}")
        elif not status and reported:
            offenders.append(f"-m {module}: reported drift but exited 0 - {text.splitlines()[0]}")
    if _signature(path) != before:
        offenders.append(f"-m {module} wrote {document} in compare mode")
    return offenders


def repair_command_offenders(tmp_path: pathlib.Path) -> list[str]:
    """Run every documented repair command in compare mode against a copy of its document."""
    offenders: list[str] = []
    for case in GENERATORS:
        copy = isolated_document(tmp_path, case.document)
        entry = partial(importlib.import_module(case.module).main, document=copy)
        offenders.extend(generator_offenders(case.module, entry, case.document, copy, case.verdict))
    return offenders
