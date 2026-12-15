"""Both generators: drift is a pinned verdict, the tree decides the content, and nothing is written.

A generator that silently rewrote the page it checks would make its own gate's evidence true,
so every row here asserts the tracked file's bytes are unchanged after a run.
"""

from __future__ import annotations

import pathlib
from collections.abc import Callable
from functools import partial

import pytest

from scripts.generated_document import checker
from scripts.site import property_inventory, test_harness_map
from scripts.walk_primitives import files_on_disk, read_file_text
from tests.chokepoint_paths import REPO_ROOT
from tests.release._scratch_repo import write


def cited(root: pathlib.Path) -> None:
    """Plant the paths the fixture rows cite, so only the row under test can be the red."""
    for relative in ("tests/_assertions.py", "tests/invariants/_shared.py"):
        path = root / relative
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text('"""A module the fixture rows cite."""\n', encoding="utf-8")


def module(root: pathlib.Path, name: str, docstring: str) -> pathlib.Path:
    """Write one test-support module whose first sentence is its own description."""
    path = root / "tests" / name
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(f'"""{docstring}"""\n\nVALUE = 1\n', encoding="utf-8")
    return path


def model(root: pathlib.Path, *rows: str, prose: str = "An inventory.") -> pathlib.Path:
    """Write one inventory model: one authored block, then the rows under test."""
    body = "".join(rows)
    path = root / "docs/property-inventory.toml"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(
        f'[[block]]\nkind = "prose"\ntext = """{prose}"""\n\n[[block]]\nkind = "table"\n{body}', "utf-8"
    )
    return path


def row(identifier: str, status: str = "GATED", gate: str = "`tests/invariants/_shared.py`") -> str:
    """One property row, its citations pointing at a path the live tree holds."""
    return (
        "[[block.property]]\n"
        f'id = "{identifier}"\n'
        'rule = "One rule, stated as a rule."\n'
        'owner = "the service"\n'
        'seam = "`tests/_assertions.py`"\n'
        f'gate = "{gate}"\n'
        f'status = "{status}"\n\n'
    )


def test_the_live_harness_map_matches_its_generator() -> None:
    """The committed map is the generator's own render, so a hand edit reds a gate rather than a reader."""
    assert test_harness_map.render() == read_file_text(REPO_ROOT / test_harness_map.DOC)


def test_the_harness_map_roster_is_the_tree(tmp_path: pathlib.Path) -> None:
    """The roster is the walk: a module on disk is a row, and no row names a module that is gone."""
    module(tmp_path, "_alpha.py", "The alpha double.")
    module(tmp_path, "nested/_beta.py", "The beta double.")
    rendered = test_harness_map.render(tmp_path)
    assert "| `_alpha` | The alpha double. |" in rendered
    assert "| `_beta` | The beta double. |" in rendered
    assert "| `_gamma` |" not in rendered


def test_a_new_module_appears_without_touching_a_list(tmp_path: pathlib.Path) -> None:
    """The count follows the tree, so a module added between two renders changes the page."""
    module(tmp_path, "_alpha.py", "The alpha double.")
    first = test_harness_map.render(tmp_path)
    module(tmp_path, "_delta.py", "The delta double.")
    second = test_harness_map.render(tmp_path)
    assert first.count("| `_") + 1 == second.count("| `_")


def test_the_live_map_names_every_support_module() -> None:
    """Every ``tests/**/_*.py`` support module has exactly one row in the committed page."""
    expected = {
        path.stem
        for path in files_on_disk(REPO_ROOT / "tests", "*.py")
        if path.name.startswith("_") and path.name != "__init__.py"
    }
    rendered = test_harness_map.render()
    assert {name for _, rows in test_harness_map.sections() for name, _ in rows} == expected
    assert len(rendered.splitlines()) > len(expected)


def test_a_module_without_a_docstring_is_a_generator_refusal(tmp_path: pathlib.Path) -> None:
    """The generator's own exception is pinned apart from its drift verdict: it never ran."""
    path = tmp_path / "tests/_mute.py"
    path.parent.mkdir(parents=True)
    path.write_text("VALUE = 1\n", encoding="utf-8")
    with pytest.raises(test_harness_map.HarnessMapRefusal) as refused:
        test_harness_map.render(tmp_path)
    assert refused.value.verdict == test_harness_map.MISSING_DOCSTRING


def test_a_stale_harness_map_is_a_pinned_drift_verdict(
    tmp_path: pathlib.Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """A page that differs from the render is drift, said in words, not an exit code a crash shares."""
    stale = tmp_path / "map.md"
    stale.write_text(
        test_harness_map.render().replace("| `_assertions` |", "| `_assertions` | Hand written. |", 1),
        "utf-8",
    )
    before = read_file_text(REPO_ROOT / test_harness_map.DOC)
    assert test_harness_map.main([], document=stale) == 1
    assert test_harness_map.DRIFT_VERDICT in capsys.readouterr().out
    assert read_file_text(REPO_ROOT / test_harness_map.DOC) == before


def test_rendering_elsewhere_never_lists_drift_and_never_touches_the_tracked_page(
    tmp_path: pathlib.Path,
) -> None:
    """``--render`` writes the target it is handed and leaves the tracked page byte-identical."""
    target = tmp_path / "map.md"
    target.write_text("stale\n", encoding="utf-8")
    before = read_file_text(REPO_ROOT / test_harness_map.DOC)
    assert test_harness_map.main(["--render"], document=target) == 0
    assert read_file_text(target) == test_harness_map.render()
    assert read_file_text(REPO_ROOT / test_harness_map.DOC) == before


def _door(tmp_path: pathlib.Path, root: pathlib.Path) -> Callable[[list[str]], int]:
    """The shared door over the live generator, rendering the tree planted at ``root``."""
    return checker(
        default=tmp_path / "map.md",
        render=partial(test_harness_map.render, root),
        refusal=test_harness_map.HarnessMapRefusal,
        verdict=test_harness_map.DRIFT_VERDICT,
    )


def test_a_planted_syntax_error_reaches_render_as_its_own_exception(tmp_path: pathlib.Path) -> None:
    """A half-written module raises ``SyntaxError`` out of the render, unswallowed."""
    write(tmp_path / "tests/_broken.py", "def broken(:\n")
    with pytest.raises(SyntaxError):
        test_harness_map.render(tmp_path)


def test_a_crash_and_a_refusal_are_not_read_as_drift(
    tmp_path: pathlib.Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """The three outcomes are told apart by what they print, never by their exit code alone."""
    write(tmp_path / "tests/_broken.py", "def broken(:\n")
    (tmp_path / "map.md").write_text("anything\n", encoding="utf-8")
    assert _door(tmp_path, tmp_path)([]) == 2
    crash = capsys.readouterr().out
    assert "SyntaxError" in crash and "_broken.py" in crash, crash
    assert test_harness_map.DRIFT_VERDICT not in crash, crash

    silent = tmp_path / "silent"
    write(silent / "tests/_silent.py", "VALUE = 1\n")
    assert _door(tmp_path, silent)([]) == 2
    refusal = capsys.readouterr().out
    assert test_harness_map.MISSING_DOCSTRING in refusal, refusal
    assert test_harness_map.DRIFT_VERDICT not in refusal, refusal


def test_the_live_inventory_matches_its_generator() -> None:
    """The committed inventory page is the model's render, so a hand edit reds a gate."""
    assert property_inventory.render() == read_file_text(REPO_ROOT / property_inventory.DOC)


def test_a_stale_inventory_is_a_pinned_drift_verdict(
    tmp_path: pathlib.Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """An inventory page that differs from its model is drift, said in the generator's own words."""
    stale = tmp_path / "inventory.md"
    stale.write_text(property_inventory.render() + "\nA hand-added claim.\n", encoding="utf-8")
    before = read_file_text(REPO_ROOT / property_inventory.DOC)
    assert property_inventory.main([], document=stale) == 1
    assert property_inventory.DRIFT_VERDICT in capsys.readouterr().out
    assert read_file_text(REPO_ROOT / property_inventory.DOC) == before


def test_an_unknown_block_kind_is_refused(tmp_path: pathlib.Path) -> None:
    """A block kind the renderer does not know cannot be rendered, so it is refused by name."""
    write(
        tmp_path / property_inventory.MODEL,
        '[[block]]\nkind = "diagram"\n',
    )
    with pytest.raises(property_inventory.InventoryRefusal) as refused:
        property_inventory.render(tmp_path)
    assert refused.value.verdict == property_inventory.UNKNOWN_BLOCK


INVENTORY_REFUSALS = (
    (
        "a citation the tree does not hold",
        (row("A.1", gate="`tests/invariants/_vanished.py`"),),
        property_inventory.DEAD_PATH,
    ),
    (
        "a status outside the vocabulary",
        (row("A.1", status="MOSTLY GATED"),),
        property_inventory.UNKNOWN_STATUS,
    ),
    ("one property numbered twice", (row("A.1"), row("A.1")), property_inventory.DUPLICATE_ID),
    (
        "a row that omits its rule",
        (row("A.1").replace('rule = "One rule, stated as a rule."\n', ""),),
        property_inventory.MISSING_FIELD,
    ),
    (
        "an unknown row key",
        (row("A.1").replace('owner = "the service"', 'ownr = "the service"'),),
        property_inventory.UNKNOWN_FIELD,
    ),
)


@pytest.mark.parametrize(
    ("rows", "verdict"),
    [(planted, verdict) for _id, planted, verdict in INVENTORY_REFUSALS],
    ids=[_id for _id, _planted, _verdict in INVENTORY_REFUSALS],
)
def test_the_inventory_refuses_a_row_it_cannot_check(
    tmp_path: pathlib.Path, rows: tuple[str, ...], verdict: str
) -> None:
    """A row the model cannot check is refused by its own verdict, never dropped or guessed."""
    cited(tmp_path)
    model(tmp_path, *rows)
    with pytest.raises(property_inventory.InventoryRefusal) as refused:
        property_inventory.render(tmp_path)
    assert refused.value.verdict == verdict


@pytest.fixture
def bare_names(monkeypatch: pytest.MonkeyPatch) -> None:
    """A tracked-file index holding one basename, so a bare citation has something to resolve to."""
    monkeypatch.setattr(
        property_inventory, "_tracked_names", lambda root: {"_shared.py": "tests/invariants/_shared.py"}
    )


def test_a_citation_may_name_a_file_without_its_directory(tmp_path: pathlib.Path, bare_names: None) -> None:
    """A bare filename resolves through the tracked index, so a real file cited that way is fine."""
    cited(tmp_path)
    model(tmp_path, row("A.1", gate="`_shared.py`"))
    assert "A.1" in property_inventory.render(tmp_path)


def test_a_bare_filename_the_tree_does_not_hold_is_refused(tmp_path: pathlib.Path, bare_names: None) -> None:
    """A citation nobody can open is a dead one whether or not it carries a directory."""
    cited(tmp_path)
    model(tmp_path, row("A.1", gate="`test_settings_fail_loud.py`"))
    with pytest.raises(property_inventory.InventoryRefusal) as refused:
        property_inventory.render(tmp_path)
    assert refused.value.verdict == property_inventory.DEAD_PATH
    assert "test_settings_fail_loud.py" in refused.value.detail


def test_an_inventory_table_block_with_no_rows_is_refused(tmp_path: pathlib.Path) -> None:
    """A table that declares no rows is a missing field, so it is refused instead of drawn empty."""
    cited(tmp_path)
    path = tmp_path / property_inventory.MODEL
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text('[[block]]\nkind = "table"\n', encoding="utf-8")
    with pytest.raises(property_inventory.InventoryRefusal) as refused:
        property_inventory.render(tmp_path)
    assert refused.value.verdict == property_inventory.MISSING_FIELD


def test_the_registry_and_inventory_missing_field_verdicts_are_not_interchangeable() -> None:
    """Two modules name a missing field; a census that matches by name would greenlight a collision."""
    from scripts.site import model

    assert property_inventory.MISSING_FIELD is not model.MISSING_FIELD
    assert property_inventory.MISSING_FIELD != model.MISSING_FIELD


def test_a_pipe_in_a_property_cell_is_escaped(tmp_path: pathlib.Path) -> None:
    """A pipe inside a cell would end the column, so the rendered row carries it escaped."""
    cited(tmp_path)
    model(tmp_path, row("A.1").replace('owner = "the service"', 'owner = "the a | b service"'))
    assert "the a \\| b service" in property_inventory.render(tmp_path)


def test_a_pipe_free_cell_renders_byte_identical(tmp_path: pathlib.Path) -> None:
    """The escape touches only a pipe: an ordinary cell is published exactly as authored."""
    cited(tmp_path)
    model(tmp_path, row("A.1"))
    text = property_inventory.render(tmp_path)
    assert "| the service |" in text
    assert "the a \\| b" not in text


def test_a_prose_block_is_published_verbatim(tmp_path: pathlib.Path) -> None:
    """Authored prose is not a table, so the model's text reaches the page unchanged."""
    cited(tmp_path)
    model(tmp_path, row("A.1"), prose="Read this first.")
    assert "Read this first." in property_inventory.render(tmp_path)


def test_rendering_the_inventory_never_touches_the_tracked_page(tmp_path: pathlib.Path) -> None:
    """``--render`` writes the target it is handed and leaves the tracked page byte-identical."""
    target = tmp_path / "inventory.md"
    target.write_text("stale\n", encoding="utf-8")
    before = read_file_text(REPO_ROOT / property_inventory.DOC)
    assert property_inventory.main(["--render"], document=target) == 0
    assert read_file_text(target) == property_inventory.render(REPO_ROOT)
    assert read_file_text(REPO_ROOT / property_inventory.DOC) == before
