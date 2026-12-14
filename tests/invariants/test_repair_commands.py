"""Every declared repair verb rejects a drifted copy and repairs a stale one."""

from __future__ import annotations

import ast
import importlib
import os
import pathlib

import pytest

from tests._walk_primitives import read_file_text
from tests.chokepoint_paths import REPO_ROOT
from tests.invariants._repair_generators import (
    GENERATORS,
    _RepairCase,
    _signature,
    generator_offenders,
    isolated_document,
    repair_command_offenders,
    run_default,
    run_generator,
    verdict_for,
)

_RENDER_VERB = "--render"
#: The one implementation the delegating scripts reach; the roster follows the import (#2275).
_REPAIR_DOOR = "scripts.generated_doc.run"


def _render_scripts() -> set[str]:
    """Every tracked script carrying the ``--render`` verb: quoting it, or delegating.

    Delegation counts, so a script routing its verb through the shared door is declared
    too; the door's own module is the verb's home, not a document with a verb of its own.
    """
    door_module = _REPAIR_DOOR.rsplit(".", 1)[0]
    return {
        f"scripts.{path.stem}"
        for path in (REPO_ROOT / "scripts").glob("*.py")
        if f"scripts.{path.stem}" != door_module
        and (_names_the_verb(read_file_text(path)) or _reaches_the_repair_door(read_file_text(path)))
    }


def _names_the_verb(source: str) -> bool:
    """A quoted spelling in any style counts; the verb inside prose does not."""
    return any(
        isinstance(node, ast.Constant) and node.value == _RENDER_VERB for node in ast.walk(ast.parse(source))
    )


def _reaches_the_repair_door(source: str) -> bool:
    """Whether the module imports the shared verb implementation instead of quoting it.

    Every import form counts -- ``from door import run``, ``import door``, ``import door as g``
    -- because the roster asks whether the script reaches the door, not which symbol it takes.
    """
    module = _REPAIR_DOOR.rsplit(".", 1)[0]
    for node in ast.walk(ast.parse(source)):
        if isinstance(node, ast.ImportFrom) and node.module == module:
            return True
        if isinstance(node, ast.Import) and any(alias.name == module for alias in node.names):
            return True
    return False


def test_the_render_roster_sees_every_quoted_spelling(
    tmp_path: pathlib.Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A script spelling the verb with single quotes carries the door too; prose does not."""
    scripts = tmp_path / "scripts"
    scripts.mkdir()
    (scripts / "double.py").write_text('if "--render" in argv:\n    pass\n', encoding="utf-8")
    (scripts / "single.py").write_text("if '--render' in argv:\n    pass\n", encoding="utf-8")
    (scripts / "prose.py").write_text('"""Pass --render to regenerate."""\n', encoding="utf-8")
    monkeypatch.setattr(f"{__name__}.REPO_ROOT", tmp_path)
    assert _render_scripts() == {"scripts.double", "scripts.single"}


def test_the_door_module_itself_is_not_a_generator(
    tmp_path: pathlib.Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Kills a roster that declares the verb's own home: the door spells the flag, not a document.

    Mutant: drop the door-module exclusion -- ``scripts.generated_doc`` enters the roster and
    the equality row reds, because no repair case owns it.
    """
    scripts = tmp_path / "scripts"
    scripts.mkdir()
    (scripts / "generated_doc.py").write_text('if "--render" in argv:\n    pass\n', encoding="utf-8")
    (scripts / "real_doc.py").write_text('if "--render" in argv:\n    pass\n', encoding="utf-8")
    monkeypatch.setattr(f"{__name__}.REPO_ROOT", tmp_path)
    assert _render_scripts() == {"scripts.real_doc"}


def test_the_roster_sees_a_script_that_delegates_the_verb(
    tmp_path: pathlib.Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Kills a literal-only roster: a script reaching the shared door carries the verb.

    Mutant: drop the delegation arm -- the delegating module leaves the roster while the
    repair table still declares it. The aliased/other_symbol decoys kill a spelling-only match.
    """
    scripts = tmp_path / "scripts"
    scripts.mkdir()
    (scripts / "delegating.py").write_text(
        "from scripts.generated_doc import run\n\n\ndef main(argv):\n    return run(DOC, render, argv)\n",
        encoding="utf-8",
    )
    (scripts / "unrelated.py").write_text("from utils.paths import REPO_ROOT\n", encoding="utf-8")
    (scripts / "aliased.py").write_text("import scripts.generated_doc as gdoc\n", encoding="utf-8")
    (scripts / "other_symbol.py").write_text(
        "from scripts.generated_doc import report_text\n", encoding="utf-8"
    )
    monkeypatch.setattr(f"{__name__}.REPO_ROOT", tmp_path)
    assert _render_scripts() == {"scripts.aliased", "scripts.delegating", "scripts.other_symbol"}


def test_the_repair_table_declares_every_render_verb_script() -> None:
    """A fourth script that grows a ``--render`` verb must be declared here, or this reds."""
    declared = {case.module for case in GENERATORS}
    assert declared == _render_scripts(), (
        f"GENERATORS={sorted(declared)} vs scripts with a --render verb={sorted(_render_scripts())}"
    )
    unnamed = [
        case.module
        for case in GENERATORS
        if case.module.rsplit(".", 1)[-1] not in read_file_text(REPO_ROOT / case.document)
    ]
    assert not unnamed, f"documents that never name their own repair generator: {unnamed}"


@pytest.mark.parametrize("case", GENERATORS, ids=lambda case: case.module)
def test_compare_mode_rejects_a_drifted_copy(case: _RepairCase, tmp_path: pathlib.Path) -> None:
    """A drifted copy exits non-zero and the generator prints its own exported verdict."""
    target = isolated_document(tmp_path, case.document, case.rejected)
    status, output = run_generator(case.module, target, [])
    assert status != 0, f"-m {case.module} accepted a drifted document"
    assert case.verdict in output, output


@pytest.mark.parametrize("case", GENERATORS, ids=lambda case: case.module)
def test_each_documented_render_verb_repairs_a_stale_copy(case: _RepairCase, tmp_path: pathlib.Path) -> None:
    """``--render`` restores the copy to the live text read before the run, and leaves the live tree alone."""
    live_path = REPO_ROOT / case.document
    live_before = read_file_text(live_path)
    live_signature = _signature(live_path)
    target = isolated_document(tmp_path, case.document, case.stale)
    planted = read_file_text(target)
    assert planted != live_before, "the planted copy is not stale"
    status, output = run_generator(case.module, target, ["--render"])
    assert status == 0, output
    repaired = read_file_text(target)
    assert repaired != planted, f"-m {case.module} --render did not write the stale copy"
    assert repaired == live_before, f"-m {case.module} --render wrote text the live document never had"
    assert _signature(live_path) == live_signature, f"-m {case.module} --render wrote the live tree"


@pytest.mark.parametrize("case", GENERATORS, ids=lambda case: case.module)
def test_the_cli_default_document_is_the_documented_one(case: _RepairCase) -> None:
    """The no-argument CLI must read the document the roster names, and find it current."""
    module = importlib.import_module(case.module)
    assert module.DOC == REPO_ROOT / case.document
    status, output = run_default(case.module, [])
    assert status == 0, output


@pytest.mark.parametrize("case", GENERATORS, ids=lambda case: case.module)
def test_no_repair_verb_can_write_the_live_tree(case: _RepairCase, tmp_path: pathlib.Path) -> None:
    """The write lands on the given copy and nowhere else: no module constant can redirect it."""
    live_path = REPO_ROOT / case.document
    live_before = read_file_text(live_path)
    live_signature = _signature(live_path)
    target = isolated_document(tmp_path, case.document, case.stale)
    status, output = run_generator(case.module, target, ["--render"])
    assert status == 0, output
    assert read_file_text(target) == live_before, f"-m {case.module} --render ignored the path it was given"
    assert _signature(live_path) == live_signature, f"-m {case.module} wrote the live tree"


def test_documented_repair_commands_run(tmp_path: pathlib.Path) -> None:
    """Every documented repair command runs in compare mode against a copy."""
    live = {case.document: _signature(REPO_ROOT / case.document) for case in GENERATORS}
    offenders = repair_command_offenders(tmp_path)
    assert not offenders, "; ".join(offenders)
    touched = [document for document, before in live.items() if _signature(REPO_ROOT / document) != before]
    assert not touched, f"a compare-mode generator rewrote the live tree: {touched}"


def test_the_write_band_sees_a_same_bytes_rewrite(tmp_path: pathlib.Path) -> None:
    """A rewrite that reproduces the same bytes is invisible to a content comparison, so the
    guard compares the file's signature instead."""
    doc = tmp_path / "doc.md"
    doc.write_text("generated\n", encoding="utf-8")
    os.utime(doc, (0, 0))
    before = _signature(doc)
    identical = doc.read_text(encoding="utf-8")
    doc.write_text(identical, encoding="utf-8")
    assert doc.read_text(encoding="utf-8") == identical
    assert _signature(doc) != before


def test_the_repair_gate_bites_a_generator_that_rewrites_its_document(tmp_path: pathlib.Path) -> None:
    """A compare-mode run that changes its document or rewrites it identically must red."""
    doc = tmp_path / "doc.md"
    doc.write_text("generated\n", encoding="utf-8")
    os.utime(doc, (0, 0))

    def writing(argv: list[str]) -> int:
        del argv
        doc.write_text("rewritten\n", encoding="utf-8")
        return 0

    offenders = generator_offenders(
        "fake.gen", writing, "doc.md", doc, verdict_for("docs/architecture-ssrf.md")
    )
    assert offenders == ["-m fake.gen wrote doc.md in compare mode"], offenders

    def touching(argv: list[str]) -> int:
        del argv
        doc.write_text(doc.read_text(encoding="utf-8"), encoding="utf-8")
        return 0

    touched = generator_offenders(
        "fake.gen", touching, "doc.md", doc, verdict_for("docs/architecture-ssrf.md")
    )
    assert touched == ["-m fake.gen wrote doc.md in compare mode"], touched


def test_the_repair_gate_stays_quiet_when_a_generator_only_prints(tmp_path: pathlib.Path) -> None:
    """The same door must not red a compare-mode run that writes nothing."""
    doc = tmp_path / "doc.md"
    doc.write_text("generated\n", encoding="utf-8")

    def printing(argv: list[str]) -> int:
        del argv
        print("doc.md matches the generated live inventory")
        return 0

    assert (
        generator_offenders("fake.gen", printing, "doc.md", doc, verdict_for("docs/architecture-ssrf.md"))
        == []
    )


def test_the_repair_gate_bites_a_generator_that_reports_drift_then_exits_zero(tmp_path) -> None:
    """A run that prints its drift verdict and still exits 0 must not read as clean."""
    doc = tmp_path / "doc.md"
    doc.write_text("generated\n", encoding="utf-8")
    verdict = verdict_for("docs/architecture-ssrf.md")

    def drifting(argv: list[str]) -> int:
        del argv
        print(f"doc.md: {verdict}")
        return 0

    expected = f"-m fake.gen: reported drift but exited 0 - doc.md: {verdict}"
    assert generator_offenders("fake.gen", drifting, "doc.md", doc, verdict) == [expected]


def test_the_repair_gate_reads_each_generators_own_verdict(tmp_path: pathlib.Path) -> None:
    """One generator's verdict string must not excuse another generator's exit 1."""
    doc = tmp_path / "doc.md"
    doc.write_text("generated\n", encoding="utf-8")

    inventory = verdict_for("docs/gate-exemption-live.md")

    def exempting(argv: list[str]) -> int:
        del argv
        print(f"gate-exemption-live.md: {inventory}")
        return 1

    expected = f"-m fake.gen: non-zero exit without its drift verdict - gate-exemption-live.md: {inventory}"
    layout = verdict_for("docs/architecture-ssrf.md")
    assert generator_offenders("fake.gen", exempting, "doc.md", doc, layout) == [expected]
    assert (
        generator_offenders("fake.gen", exempting, "doc.md", doc, verdict_for("docs/gate-exemption-live.md"))
        == []
    )


def test_the_repair_gate_tells_a_crash_from_a_verdict_less_exit(tmp_path: pathlib.Path) -> None:
    """A crash and a silent exit both exit 1, so the message must name which one happened."""
    doc = tmp_path / "doc.md"
    doc.write_text("generated\n", encoding="utf-8")

    def crashing(argv: list[str]) -> int:
        del argv
        raise ValueError("boom")

    def silent(argv: list[str]) -> int:
        del argv
        return 2

    verdict = verdict_for("docs/architecture-ssrf.md")
    assert generator_offenders("fake.gen", crashing, "doc.md", doc, verdict) == [
        "-m fake.gen: crash - ValueError: boom"
    ]
    assert generator_offenders("fake.gen", silent, "doc.md", doc, verdict) == [
        "-m fake.gen: non-zero exit without its drift verdict - silent, status 2"
    ]

    def printing_traceback(argv: list[str]) -> int:
        del argv
        print("Traceback (most recent call last):")
        print("ModuleNotFoundError: No module named 'ghost'")
        return 1

    traced = generator_offenders("fake.gen", printing_traceback, "doc.md", doc, verdict)
    assert traced == ["-m fake.gen: crash - Traceback (most recent call last):"], traced


def test_gate_exemption_live_matches_generator() -> None:
    """The committed inventory must pass its own compare-mode run, which is its own oracle."""
    inventory_doc = REPO_ROOT / "docs/gate-exemption-live.md"
    status, output = run_generator("scripts.gen_gate_exemptions", inventory_doc, [])
    assert status == 0, output


def test_gate_exemption_live_bites_a_stale_row(tmp_path: pathlib.Path) -> None:
    """A hand-added row makes the real compare mode print its verdict and exit 1."""
    committed = read_file_text(REPO_ROOT / "docs/gate-exemption-live.md")
    planted = tmp_path / "gate-exemption-live.md"
    planted.write_text(
        committed + "\n| `ghost-rule` | `ghost.py` | skip (path-keyed) | hand-typed row |", encoding="utf-8"
    )
    status, output = run_generator("scripts.gen_gate_exemptions", planted, [])
    assert status == 1, output
    assert verdict_for("docs/gate-exemption-live.md") in output, output


def test_every_documented_generator_names_a_document_that_exists() -> None:
    """A doc typo would otherwise make the before/after comparison watch nothing."""
    missing = [case.document for case in GENERATORS if not (REPO_ROOT / case.document).is_file()]
    assert not missing, f"repair-command table names documents that do not exist: {missing}"
