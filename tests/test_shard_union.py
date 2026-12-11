"""The shard-union assertion: the four battery shards' JUnit must partition the collection."""

from __future__ import annotations

from pathlib import Path

import pytest

from scripts.shard_union import (
    DISAGREE,
    MISSING,
    OK,
    TOTAL,
    junit_identity,
    main,
    read_collected,
    read_junit,
    verdicts,
)

_JUNIT = "junit"


def _junit(root: Path, shard: int, *cases: tuple[str, str]) -> Path:
    """One shard worker file: (classname, name) per testcase, as pytest writes it."""
    root.mkdir(parents=True, exist_ok=True)
    body = "".join(f'<testcase classname="{name}" name="{case}"/>' for name, case in cases)
    path = root / f"junit-battery-{shard}.xml"
    path.write_text(f"<testsuite>{body}</testsuite>", encoding="utf-8")
    return path


def _collected(path: Path, *nodeids: str) -> Path:
    """The inventory the door writes: one node id per line, then pytest's summary."""
    summary = f"{len(nodeids)} tests collected in 0.01s"
    path.write_text("\n".join([*nodeids, summary]) + "\n", encoding="utf-8")
    return path


def test_an_id_in_two_shards_is_named_as_disagreement(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """A duplicate slot is invisible per shard: each shard still ran something."""
    collected = _collected(tmp_path / "collected-ids.txt", "tests/a.py::test_one")
    _junit(tmp_path / _JUNIT, 1, ("tests.a", "test_one"))
    _junit(tmp_path / _JUNIT, 2, ("tests.a", "test_one"))
    assert main([str(tmp_path / _JUNIT), str(collected)]) == 1
    out = capsys.readouterr().out
    disagree = next(line for line in out.splitlines() if line.startswith(DISAGREE))
    assert "tests.a::test_one" in disagree


def test_the_exact_partition_is_quiet(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    collected = _collected(tmp_path / "ids.txt", "tests/a.py::test_one", "tests/b.py::TestB::test_two")
    _junit(tmp_path / _JUNIT, 1, ("tests.a", "test_one"))
    _junit(tmp_path / _JUNIT, 2, ("tests.b.TestB", "test_two"))
    assert main([str(tmp_path / _JUNIT), str(collected)]) == 0
    assert capsys.readouterr().out.splitlines() == [f"{OK}: 2 ids, each ran exactly once across the shards"]


def test_a_collected_id_in_no_shard_is_named_missing(tmp_path: Path) -> None:
    expected = {"tests.a::test_one": 1, "tests.b::test_two": 1}
    lines = verdicts(expected, {"tests.a::test_one": 1})
    missing = next(line for line in lines if line.startswith(MISSING))
    assert "tests.b::test_two" in missing
    assert any(line.startswith(TOTAL) for line in lines)


def test_a_duplicate_inside_one_shard_is_still_a_duplicate(tmp_path: Path) -> None:
    """A set-shaped reader would report the multiset partition as exact."""
    collected = _collected(tmp_path / "ids.txt", "tests/a.py::test_one")
    _junit(tmp_path / _JUNIT, 1, ("tests.a", "test_one"), ("tests.a", "test_one"))
    lines = verdicts(read_collected(collected), read_junit(tmp_path / _JUNIT))
    assert any(line.startswith(DISAGREE) for line in lines)


def test_a_junit_id_that_was_never_collected_is_named_disagree(tmp_path: Path) -> None:
    collected = _collected(tmp_path / "ids.txt", "tests/a.py::test_one")
    _junit(tmp_path / _JUNIT, 1, ("tests.a", "test_one"), ("tests.a", "test_ghost"))
    lines = verdicts(read_collected(collected), read_junit(tmp_path / _JUNIT))
    disagree = next(line for line in lines if line.startswith(DISAGREE))
    assert "tests.a::test_ghost" in disagree


@pytest.mark.parametrize(
    "content",
    ["", "no tests collected in 0.00s\n", "no tests collected (19 deselected) in 0.60s\n"],
    ids=["empty-file", "nothing-collected", "everything-deselected"],
)
def test_an_empty_collection_is_refused_by_name(tmp_path: Path, content: str) -> None:
    path = tmp_path / "collected-ids.txt"
    path.write_text(content, encoding="utf-8")
    with pytest.raises(ValueError, match="no collected node ids"):
        read_collected(path)


@pytest.mark.parametrize(
    "line",
    ["tests/a.py", "ERROR tests/a.py - ImportError", "tests/a.py: 2 warnings"],
    ids=["bare-file", "collection-error", "sibling-warning"],
)
def test_a_collection_line_that_is_not_a_node_id_is_refused_by_name(tmp_path: Path, line: str) -> None:
    """The old reader dropped it: a collected file line with no test vanished silently."""
    path = tmp_path / "collected-ids.txt"
    path.write_text(f"{line}\n1 test collected in 0.01s\n", encoding="utf-8")
    with pytest.raises(ValueError) as refusal:
        read_collected(path)
    assert "not a collected node id" in str(refusal.value)
    assert line in str(refusal.value)


@pytest.mark.parametrize(
    ("nodeid", "identity"),
    [
        ("tests/a.py::test_one", "tests.a::test_one"),
        ("tests/a.py::TestA::test_one", "tests.a.TestA::test_one"),
        ("tests/a.py::test_one[x-y]", "tests.a::test_one[x-y]"),
        ("tests/a.py::TestA::test_one[1::2]", "tests.a.TestA::test_one[1::2]"),
    ],
    ids=["function", "class", "param", "param-with-separator"],
)
def test_the_identity_is_pytest_junit_shape(nodeid: str, identity: str) -> None:
    assert junit_identity(nodeid) == identity


def test_a_testcase_without_a_classname_is_refused_by_file(tmp_path: Path) -> None:
    path = tmp_path / _JUNIT / "junit-battery-1.xml"
    path.parent.mkdir()
    path.write_text('<testsuite><testcase name="test_one"/></testsuite>', encoding="utf-8")
    with pytest.raises(ValueError, match="junit-battery-1.xml"):
        read_junit(tmp_path / _JUNIT)


def test_a_junit_directory_with_no_files_is_refused(tmp_path: Path) -> None:
    with pytest.raises(ValueError, match="no junit files"):
        read_junit(tmp_path)


def test_the_cli_refuses_malformed_junit_by_name(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    root = tmp_path / _JUNIT
    root.mkdir()
    (root / "junit-battery-1.xml").write_text("<testsuite>", encoding="utf-8")
    collected = _collected(tmp_path / "ids.txt", "tests/a.py::test_one")
    assert main([str(root), str(collected)]) == 1
    assert "refusing" in capsys.readouterr().err


def test_the_cli_refuses_a_missing_collected_file_by_name(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    _junit(tmp_path / _JUNIT, 1, ("tests.a", "test_one"))
    absent = tmp_path / "absent.txt"
    assert main([str(tmp_path / _JUNIT), str(absent)]) == 1
    assert absent.name in capsys.readouterr().err


def test_the_cli_usage_is_refused(capsys: pytest.CaptureFixture[str]) -> None:
    assert main([]) == 2
    assert "usage" in capsys.readouterr().err
