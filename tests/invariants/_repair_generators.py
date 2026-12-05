"""Run each documented repair generator in compare mode, never against the live tree.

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

import pytest

from tests.chokepoint_paths import REPO_ROOT

#: Each documented repair command, the document its compare mode must not touch, and
#: the verdict only its own drift-reporting path prints.
GENERATORS: tuple[tuple[str, str, str], ...] = (
    ("scripts.gen_gate_exemptions", "docs/gate-exemption-live.md", "differs from generated live inventory"),
    ("scripts.gen_ssrf_symbol_index", "docs/architecture-ssrf.md", "does not resolve against the live tree"),
    ("scripts.gen_project_layout", "README.md", "drifted from the workspace manifest"),
)

_CRASH_MARKERS = ("Traceback", "ModuleNotFoundError", "ImportError", "AttributeError")


def verdict_for(document: str) -> str:
    """The one drift verdict the generator owning ``document`` prints."""
    return next(verdict for _, candidate, verdict in GENERATORS if candidate == document)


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
    for module, document, verdict in GENERATORS:
        entry = importlib.import_module(module).main
        copy = isolated_document(monkeypatch, tmp_path, module, document)
        offenders.extend(generator_offenders(module, entry, document, copy, verdict))
    return offenders
