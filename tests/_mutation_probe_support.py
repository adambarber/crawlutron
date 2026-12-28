"""Shared helpers for mutation probe tests."""

from __future__ import annotations

import json
from collections.abc import Mapping
from pathlib import Path

import pytest

import scripts.mutation_probe as probe

_STATS = {"total": 100, "no_tests": 0, "skipped": 0, "killed": 50}


def _workspace(root: Path) -> Path:
    root.mkdir(parents=True, exist_ok=True)
    (root / "pyproject.toml").write_text('[tool.uv.workspace]\nmembers = ["packages/*"]\n', encoding="utf-8")
    (root / "pytest.ini").write_text(
        "[pytest]\naddopts = -q\nfilterwarnings = error\ntimeout = 120\n", encoding="utf-8"
    )
    (root / "README.md").write_text("# fixture\n", encoding="utf-8")
    return root


def _member(root: Path, name: str, *, lines: int, tests: bool = True) -> Path:
    member = root / "packages" / name
    (member / "src" / name).mkdir(parents=True)
    (member / "src" / name / "__init__.py").write_text("VALUE = 1\n" * lines, encoding="utf-8")
    (member / "pyproject.toml").write_text(f'[project]\nname = "{name}"\nversion = "0.1.0"\n')
    if tests:
        (member / "tests").mkdir()
        (member / "tests" / "test_value.py").write_text("def test_value() -> None:\n    assert True\n")
    return member


def _staged(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    staging = tmp_path / "staging"
    staging.mkdir()
    monkeypatch.setattr(
        probe, "mutation_scope", lambda _root: ("packages/beta", "packages/beta/src", "tests")
    )
    monkeypatch.setattr(probe, "stage", lambda _root, _scope, **_kwargs: staging)
    monkeypatch.setattr(probe, "run_scope", lambda _staging: None)
    return staging


def _shard(index: int, count: int, **overrides: int) -> dict[str, int]:
    stats = {
        "killed": 1,
        "survived": 0,
        "total": 1,
        "no_tests": 0,
        "skipped": 0,
        "suspicious": 0,
        "timeout": 0,
        "segfault": 0,
        "shard_index": index,
        "shard_count": count,
    }
    stats.update(overrides)
    return stats


def _merge_cli_error(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], *shards: Mapping[str, object]
) -> str:
    shard_dir = tmp_path / "stats"
    shard_dir.mkdir()
    for index, shard in enumerate(shards):
        (shard_dir / f"{index}.json").write_text(json.dumps(shard))
    expected = str(shards[0].get("shard_count", len(shards))) if shards else "2"
    assert probe.main(["--merge", str(shard_dir), "--shard-count", expected]) == 1
    return capsys.readouterr().err
