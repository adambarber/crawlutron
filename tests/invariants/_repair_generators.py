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
import shutil
from collections.abc import Callable
from typing import NamedTuple

import pytest

from scripts import gen_gate_exemptions, gen_project_layout, gen_ssrf_symbol_index
from scripts.doc_blocks import replace_fenced_body
from tests.chokepoint_paths import REPO_ROOT

_CRASH_MARKERS = ("Traceback", "ModuleNotFoundError", "ImportError", "AttributeError")


class _RepairCase(NamedTuple):
    """One documented repair command and the inputs its verb must distinguish."""

    module: str
    document: str
    verdict: str
    stale: Callable[[str], str]
    healthy: Callable[[str], bool]
    rejected: Callable[[str], str]


def _gate_exemptions_stale(text: str) -> str:
    """A hand-typed row the inventory render cannot produce."""
    return text + "\n| `ghost-rule` | `ghost.py` | skip (path-keyed) | hand-typed row |\n"


def _ssrf_index_stale(text: str) -> str:
    """A mangled index row: citations stay valid, so only ``--render`` repairs it."""
    return text.replace("| `classify` |", "| `classifx` |", 1)


def _ssrf_index_rejected(text: str) -> str:
    """A citation of a module that does not exist; compare mode must name the verdict."""
    return text + "\n`classify` (`no_such_module.py:1`)\n"


def _layout_stale(text: str) -> str:
    """A layout block that no longer names the manifest's members."""
    repaired = replace_fenced_body(text, gen_project_layout.HEADER, gen_project_layout.FENCE, "STALE LAYOUT")
    return repaired or text


GENERATORS: tuple[_RepairCase, ...] = (
    _RepairCase(
        "scripts.gen_gate_exemptions",
        "docs/gate-exemption-live.md",
        gen_gate_exemptions.DRIFT_VERDICT,
        _gate_exemptions_stale,
        lambda text: text == gen_gate_exemptions.render(),
        _gate_exemptions_stale,
    ),
    _RepairCase(
        "scripts.gen_ssrf_symbol_index",
        "docs/architecture-ssrf.md",
        gen_ssrf_symbol_index.DRIFT_VERDICT,
        _ssrf_index_stale,
        lambda text: gen_ssrf_symbol_index.index_block(text) == gen_ssrf_symbol_index.render_index(text),
        _ssrf_index_rejected,
    ),
    _RepairCase(
        "scripts.gen_project_layout",
        "README.md",
        gen_project_layout.DRIFT_VERDICT,
        _layout_stale,
        lambda text: gen_project_layout.layout_block(text) == gen_project_layout.render_layout(),
        _layout_stale,
    ),
)


def verdict_for(document: str) -> str:
    """The one drift verdict the generator owning ``document`` prints."""
    return next(case.verdict for case in GENERATORS if case.document == document)


def isolated_document(
    monkeypatch: pytest.MonkeyPatch, tmp_path: pathlib.Path, module: str, document: str
) -> pathlib.Path:
    """Copy ``document`` outside the repo, point ``module``'s ``DOC`` at it, and age its stamp."""
    target = tmp_path / pathlib.Path(document).name
    shutil.copyfile(REPO_ROOT / document, target)
    os.utime(target, (0, 0))
    monkeypatch.setattr(importlib.import_module(module), "DOC", target, raising=False)
    return target


def _signature(path: pathlib.Path) -> tuple[int, int, int] | None:
    """A write shows up as a new mtime, size or inode, so a same-content rewrite cannot hide."""
    if not path.exists():
        return None
    stats = path.stat()
    return (stats.st_mtime_ns, stats.st_size, stats.st_ino)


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
        if status and verdict not in text:
            crashed = any(marker in text for marker in _CRASH_MARKERS)
            kind = "crash" if crashed else "non-zero exit without its drift verdict"
            detail = text.splitlines()[0] if text else f"silent, status {status}"
            offenders.append(f"-m {module}: {kind} - {detail}")
    if _signature(path) != before:
        offenders.append(f"-m {module} wrote {document} in compare mode")
    return offenders


def repair_command_offenders(monkeypatch: pytest.MonkeyPatch, tmp_path: pathlib.Path) -> list[str]:
    """Run every documented repair command in compare mode against a copy of its document."""
    offenders: list[str] = []
    for case in GENERATORS:
        entry = importlib.import_module(case.module).main
        copy = isolated_document(monkeypatch, tmp_path, case.module, case.document)
        offenders.extend(generator_offenders(case.module, entry, case.document, copy, case.verdict))
    return offenders
