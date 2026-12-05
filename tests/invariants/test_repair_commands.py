"""Every documented repair verb rejects a drifted copy and repairs a stale one."""

from __future__ import annotations

import contextlib
import importlib
import io
import pathlib
from collections.abc import Callable

import pytest

from tests._walk_primitives import read_file_text
from tests.chokepoint_paths import REPO_ROOT
from tests.invariants._repair_generators import GENERATORS, _RepairCase


def _plant(
    monkeypatch: pytest.MonkeyPatch, tmp_path: pathlib.Path, case: _RepairCase, breaker: Callable[[str], str]
) -> pathlib.Path:
    """Write ``breaker(live)`` outside the repo and point the generator's ``DOC`` at it."""
    target = tmp_path / pathlib.Path(case.document).name
    live = read_file_text(REPO_ROOT / case.document)
    target.write_text(breaker(live), encoding="utf-8")
    monkeypatch.setattr(importlib.import_module(case.module), "DOC", target, raising=False)
    return target


def _run(module: str, argv: list[str]) -> tuple[int, str]:
    """Run one generator's ``main``, returning its status and captured output."""
    captured = io.StringIO()
    with contextlib.redirect_stdout(captured), contextlib.redirect_stderr(captured):
        status = importlib.import_module(module).main(argv)
    return status, captured.getvalue()


def test_the_repair_table_declares_every_documented_command() -> None:
    """The table is a declaration of three repair commands; emptying it must red."""
    assert len(GENERATORS) >= 3


@pytest.mark.parametrize("case", GENERATORS, ids=lambda case: case.module)
def test_compare_mode_rejects_a_drifted_copy(
    case: _RepairCase, tmp_path: pathlib.Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A drifted copy exits non-zero and the generator names its own exported verdict."""
    _plant(monkeypatch, tmp_path, case, case.rejected)
    status, output = _run(case.module, [])
    assert status != 0, f"-m {case.module} accepted a drifted document"
    assert case.verdict in output, output


@pytest.mark.parametrize("case", GENERATORS, ids=lambda case: case.module)
def test_each_documented_render_verb_repairs_a_stale_copy(
    case: _RepairCase, tmp_path: pathlib.Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """``--render`` repairs the copy and returns 0, and the live document is untouched."""
    live_before = read_file_text(REPO_ROOT / case.document)
    target = _plant(monkeypatch, tmp_path, case, case.stale)
    planted = read_file_text(target)
    assert not case.healthy(planted), "the planted copy is not stale"
    status, output = _run(case.module, ["--render"])
    assert status == 0, output
    repaired = read_file_text(target)
    assert repaired != planted, f"-m {case.module} --render did not write the stale copy"
    assert case.healthy(repaired), f"-m {case.module} --render left the copy stale"
    assert read_file_text(REPO_ROOT / case.document) == live_before, (
        f"-m {case.module} --render wrote the live tree"
    )
