"""Content mode of the walk survives one undecodable byte with replacement text."""

from __future__ import annotations

from pathlib import Path

from tests._walk_primitives import discovered_files


def test_content_mode_replaces_undecodable_bytes(tmp_path: Path) -> None:
    path = tmp_path / "bad.txt"
    path.write_bytes(b"\xff\xfehello")
    found = discovered_files(tmp_path, "*.txt", include_content=True)
    assert found == {path: "\ufffd\ufffdhello"}


def test_content_mode_keeps_valid_utf8_and_path_mode_unchanged(tmp_path: Path) -> None:
    path = tmp_path / "good.txt"
    path.write_text("héllo\n", encoding="utf-8")
    assert discovered_files(tmp_path, "*.txt") == (path,)
    assert discovered_files(tmp_path, "*.txt", include_content=True) == {path: "héllo\n"}
