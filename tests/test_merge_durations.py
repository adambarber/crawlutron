"""The duration-store union: the restored base plus every shard's fresh measurement."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from scripts.merge_durations import load_store, main, merge, shard_store_paths
from tests._walk_primitives import read_file_text


def _store(path: Path, content: object) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(content), encoding="utf-8")
    return path


def _shards(root: Path, stores: dict[int, object]) -> Path:
    """A shard-durations directory shaped like four downloaded artifacts."""
    for number, content in stores.items():
        _store(root / f"durations-data-battery-{number}" / ".test_durations", content)
    return root


def test_the_union_keeps_ids_only_the_base_knows() -> None:
    """The restored base carries tests this run did not execute; the union keeps them."""
    merged = merge({"tests/a.py::test_old": 2.0}, [{"tests/b.py::test_new": 1.0}])
    assert merged == {"tests/a.py::test_old": 2.0, "tests/b.py::test_new": 1.0}


def test_a_fresh_measurement_wins_over_the_base() -> None:
    """pytest-split merges measurements into the restored store; the fresh one is newer."""
    assert merge({"tests/a.py::test_one": 1.0}, [{"tests/a.py::test_one": 7.5}]) == {
        "tests/a.py::test_one": 7.5
    }


def test_every_shard_contributes_its_own_measurements() -> None:
    """Last group wins per id: shard order is the only tie rule and it is deterministic."""
    merged = merge({}, [{"a": 1.0}, {"b": 2.0}, {"a": 3.0, "c": 4.0}])
    assert merged == {"a": 3.0, "b": 2.0, "c": 4.0}


def test_a_missing_base_is_a_cold_start(tmp_path: Path) -> None:
    """A cold cache has no canonical store; that is an empty base, not a refusal."""
    assert load_store(tmp_path / ".test_durations") == {}


def test_an_unreadable_store_is_refused_by_name(tmp_path: Path) -> None:
    path = tmp_path / ".test_durations"
    path.write_text("{", encoding="utf-8")
    with pytest.raises(ValueError, match=path.name):
        load_store(path)


def test_a_non_mapping_store_is_refused(tmp_path: Path) -> None:
    path = _store(tmp_path / ".test_durations", [["tests/a.py::test_one", 1.0]])
    with pytest.raises(ValueError, match="not a mapping"):
        load_store(path)


@pytest.mark.parametrize(
    "raw",
    [
        '{"tests/a.py::test_one": true}',
        '{"tests/a.py::test_one": false}',
        '{"tests/a.py::test_one": NaN}',
        '{"tests/a.py::test_one": Infinity}',
        '{"tests/a.py::test_one": 1e999}',
        '{"tests/a.py::test_one": -1.0}',
        '{"tests/a.py::test_one": "slow"}',
    ],
    ids=[
        "bool-true",
        "bool-false",
        "nan",
        "infinity",
        "overflow",
        "negative",
        "string",
    ],
)
def test_a_non_duration_value_is_refused_by_id(tmp_path: Path, raw: str) -> None:
    """json accepts NaN/Infinity/1e999 and true is an int subclass; none is a duration."""
    path = tmp_path / ".test_durations"
    path.write_text(raw, encoding="utf-8")
    with pytest.raises(ValueError, match="tests/a.py::test_one"):
        load_store(path)


def test_shard_stores_are_discovered_in_numeric_order(tmp_path: Path) -> None:
    _shards(tmp_path / "shards", {2: {"b": 1.0}, 1: {"a": 1.0}})
    paths = shard_store_paths(tmp_path / "shards")
    assert [path.parent.name for path in paths] == [
        "durations-data-battery-1",
        "durations-data-battery-2",
    ]


def test_no_shard_store_is_refused_by_name(tmp_path: Path) -> None:
    """An empty download directory would otherwise merge as a silent no-op."""
    with pytest.raises(ValueError, match=str(tmp_path)):
        shard_store_paths(tmp_path)


def test_a_gap_in_the_shard_numbers_is_refused(tmp_path: Path) -> None:
    """A missing middle shard is namable; a missing last one needs a declared count."""
    _shards(tmp_path, {1: {"a": 1.0}, 2: {"b": 1.0}, 4: {"d": 1.0}})
    with pytest.raises(ValueError, match="3"):
        shard_store_paths(tmp_path)


def test_a_shard_directory_without_a_number_is_refused(tmp_path: Path) -> None:
    _store(tmp_path / "shards" / "not-a-shard" / ".test_durations", {"a": 1.0})
    with pytest.raises(ValueError, match="not-a-shard"):
        shard_store_paths(tmp_path / "shards")


def test_the_cli_writes_the_union(tmp_path: Path) -> None:
    base = _store(tmp_path / "canonical" / ".test_durations", {"a": 1.0})
    _shards(tmp_path / "shards", {1: {"a": 2.0, "b": 1.0}, 2: {"c": 1.0}})
    out = tmp_path / "out" / ".test_durations"
    argv = ["--base", str(base), "--shards", str(tmp_path / "shards"), "--out", str(out)]
    assert main(argv) == 0
    assert json.loads(read_file_text(out)) == {"a": 2.0, "b": 1.0, "c": 1.0}


def test_the_cli_refuses_before_writing(tmp_path: Path) -> None:
    """A refused shard store must fail the step, and never leave a partial output."""
    shards = _shards(tmp_path / "shards", {1: {"a": 1.0}})
    (shards / "durations-data-battery-1" / ".test_durations").write_text("{", encoding="utf-8")
    out = tmp_path / "out" / ".test_durations"
    argv = ["--base", str(tmp_path / "absent"), "--shards", str(shards), "--out", str(out)]
    assert main(argv) == 1
    assert not out.exists()
