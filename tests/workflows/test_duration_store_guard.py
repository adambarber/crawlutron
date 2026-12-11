"""A split run over an unreadable duration store degrades by name, never crashes."""

from __future__ import annotations

import json
import os
from pathlib import Path

import pytest

from tests._duration_store_guard import VERDICT, pytest_configure
from tests._walk_primitives import read_file_text

_STORE = ".test_durations"
_QUARANTINED = ".test_durations.unreadable"
_HEALTHY = {"tests/a.py::test_one": 1.0, "tests/b.py::test_two": 2.0}


def _run(
    tmp_path: Path,
    content: bytes | None,
    *,
    splits: int | None = 4,
    group: int | None = 1,
    store: bool = True,
    named: bool = True,
) -> None:
    """Configure one run over a store holding ``content`` (``None``: absent)."""
    path = tmp_path / _STORE
    if content is not None:
        path.write_bytes(content)
    config = pytest.Config.fromdictargs({}, ["-p", "no:capture"])
    config.option.splits = splits
    config.option.group = group
    config.option.store_durations = store
    config.option.durations_path = str(path) if named else None
    pytest_configure(config)


def _store(tmp_path: Path) -> Path:
    return tmp_path / _STORE


def _quarantined(tmp_path: Path) -> Path:
    return tmp_path / _QUARANTINED


@pytest.mark.parametrize(
    "content",
    [
        b'{"tests/a.py::test_one": 1.0, "tests/b.py::test_tw',
        b"",
        b'{"tests/a.py::test_one": "\xff"}',
        b'"oops"',
        b'{"tests/a.py::test_one": "slow"}',
        b"[1]",
        b'[["tests/a.py::test_one"]]',
        b'[["tests/a.py::test_one", "slow"]]',
        b'{"tests/a.py::test_one": true}',
        b'{"tests/a.py::test_one": NaN}',
        b'{"tests/a.py::test_one": Infinity}',
        b'{"tests/a.py::test_one": 1e999}',
        b'{"tests/a.py::test_one": -1.0}',
        b'[["tests/a.py::test_one", true]]',
    ],
    ids=[
        "truncated-mid-write",
        "empty",
        "undecodable-byte",
        "not-an-object",
        "non-numeric",
        "malformed-legacy-list",
        "short-pair",
        "non-numeric-pair",
        "boolean-duration",
        "nan-duration",
        "infinite-duration",
        "overflow-duration",
        "negative-duration",
        "boolean-legacy-pair",
    ],
)
def test_an_unreadable_store_is_named_and_moved_aside(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], content: bytes
) -> None:
    """Each shape crashes pytest-split unnamed; the guard must name it instead."""
    _run(tmp_path, content)
    assert VERDICT in capsys.readouterr().err
    assert not _store(tmp_path).exists()
    assert read_file_text(_quarantined(tmp_path), errors="replace") == content.decode(errors="replace")


def test_a_missing_store_stays_quiet(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    """pytest-split already handles an absent store: no degrade, nothing to move."""
    _run(tmp_path, None)
    assert capsys.readouterr().err == ""
    assert not _quarantined(tmp_path).exists()


def test_a_healthy_store_is_left_byte_identical(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    """The quiet side: a readable store must not be touched or announced."""
    expected = json.dumps(_HEALTHY, sort_keys=True, indent=4)
    _run(tmp_path, expected.encode())
    assert capsys.readouterr().err == ""
    assert read_file_text(_store(tmp_path)) == expected


def test_the_legacy_list_form_is_still_readable(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    """pytest-split converts a list of pairs to a dict, so it is not a degrade."""
    content = b'[["tests/a.py::test_one", 1.0]]'
    _run(tmp_path, content)
    assert capsys.readouterr().err == ""
    assert read_file_text(_store(tmp_path)) == content.decode()


def test_a_plain_run_never_inspects_the_store(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    """No sharding and no store write means nothing reads it, so a corrupt one is left alone."""
    _run(tmp_path, b"{", splits=None, group=None, store=False)
    assert capsys.readouterr().err == ""
    assert read_file_text(_store(tmp_path)) == "{"


def test_a_store_write_without_sharding_still_degrades(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """--store-durations alone registers the cache plugin, whose read crashes the same way."""
    _run(tmp_path, b"{", splits=None, group=None, store=True)
    assert VERDICT in capsys.readouterr().err
    assert not _store(tmp_path).exists()


def test_a_shard_racing_an_already_moved_store_does_not_crash(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """Four shards share one path: only the shard that moved the store announces it.

    The loser sees the file present, then gone at the rename; a stale read is
    the race, so it is reached by letting a sibling rename between the steps.
    """
    _run(tmp_path, b"{")
    assert VERDICT in capsys.readouterr().err
    _quarantined(tmp_path).rename(_store(tmp_path))
    original = os.replace

    def _losing_rename(source: str | os.PathLike[str], target: str | os.PathLike[str]) -> None:
        original(source, target)
        original(source, target)

    with pytest.MonkeyPatch.context() as patch:
        patch.setattr(os, "replace", _losing_rename)
        _run(tmp_path, None)
    assert capsys.readouterr().err == ""
    assert read_file_text(_quarantined(tmp_path)) == "{"


def test_a_rename_that_fails_for_another_reason_is_not_swallowed(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """Only the race is tolerated: a permission failure must surface, not print a verdict."""

    def _refused(source: str | os.PathLike[str], target: str | os.PathLike[str]) -> None:
        raise PermissionError(source, target)

    _store(tmp_path).write_bytes(b"{")
    with pytest.MonkeyPatch.context() as patch:
        patch.setattr(os, "replace", _refused)
        with pytest.raises(PermissionError):
            _run(tmp_path, None)
    assert capsys.readouterr().err == ""


def test_an_unnamed_durations_path_stays_quiet(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    """Without pytest-split's path option there is no store to judge."""
    _store(tmp_path).write_bytes(b"{")
    _run(tmp_path, None, named=False)
    assert capsys.readouterr().err == ""
    assert read_file_text(_store(tmp_path)) == "{"


def test_a_zero_duration_is_still_a_measurement(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    """A sub-millisecond test stores 0.0; refusing it would quarantine a healthy store."""
    _run(tmp_path, b'{"tests/a.py::test_one": 0.0}')
    assert capsys.readouterr().err == ""
    assert _store(tmp_path).exists()
