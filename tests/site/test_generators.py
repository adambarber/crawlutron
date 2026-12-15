"""Both generators: drift is a pinned verdict, the tree decides the content, and nothing is written.

A generator that silently rewrote the page it checks would make its own gate's evidence true,
so every row here asserts the tracked file's bytes are unchanged after a run.
"""

from __future__ import annotations

import pathlib

import pytest

from scripts.site import property_inventory, test_harness_map
from scripts.walk_primitives import files_on_disk, read_file_text
from tests.chokepoint_paths import REPO_ROOT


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


def test_a_citation_the_tree_does_not_hold_is_refused(tmp_path: pathlib.Path) -> None:
    """A row citing a path nobody can open is a fact with no source of truth."""
    cited(tmp_path)
    model(tmp_path, row("A.1", gate="`tests/invariants/_vanished.py`"))
    with pytest.raises(property_inventory.InventoryRefusal) as refused:
        property_inventory.render(tmp_path)
    assert refused.value.verdict == property_inventory.DEAD_PATH


def test_a_status_outside_the_vocabulary_is_refused(tmp_path: pathlib.Path) -> None:
    """A status the page's own legend does not define cannot be published."""
    cited(tmp_path)
    model(tmp_path, row("A.1", status="MOSTLY GATED"))
    with pytest.raises(property_inventory.InventoryRefusal) as refused:
        property_inventory.render(tmp_path)
    assert refused.value.verdict == property_inventory.UNKNOWN_STATUS


def test_one_property_cannot_be_numbered_twice(tmp_path: pathlib.Path) -> None:
    """Two rows numbered alike make every cross-reference to the number ambiguous."""
    cited(tmp_path)
    model(tmp_path, row("A.1"), row("A.1"))
    with pytest.raises(property_inventory.InventoryRefusal) as refused:
        property_inventory.render(tmp_path)
    assert refused.value.verdict == property_inventory.DUPLICATE_ID


def test_an_unknown_row_key_is_refused(tmp_path: pathlib.Path) -> None:
    """A misspelled row key would otherwise drop a field without telling anyone."""
    cited(tmp_path)
    model(tmp_path, row("A.1").replace('owner = "the service"', 'ownr = "the service"'))
    with pytest.raises(property_inventory.InventoryRefusal) as refused:
        property_inventory.render(tmp_path)
    assert refused.value.verdict == property_inventory.UNKNOWN_FIELD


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
