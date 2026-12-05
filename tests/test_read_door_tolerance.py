"""The walk door decodes strictly by default, tolerantly where a sweep says so.

One undecodable byte in a shell script must not turn a directory walk into a
decode crash; every other caller keeps the loud default.
"""

import pathlib

import pytest

from tests._walk_primitives import (
    reachable_command_texts,
    read_file_text,
)

_UNDECODABLE = b"#!/bin/sh\nprintf '\xff\xfe'\n"


def _tree_with_an_undecodable_script(tmp_path: pathlib.Path) -> pathlib.Path:
    """A repo root whose one reachable script cannot be decoded as UTF-8."""
    scripts = tmp_path / "scripts"
    scripts.mkdir()
    (scripts / "decoy.sh").write_bytes(_UNDECODABLE)
    return tmp_path


def test_the_sweep_carries_on_past_an_undecodable_script(tmp_path) -> None:
    """The tolerant read is stated at the call site, not implied and then lost."""
    root = _tree_with_an_undecodable_script(tmp_path)
    texts = reachable_command_texts("bash scripts/decoy.sh", root)
    assert len(texts) == 2, "the sweep did not reach the script it was pointed at"
    assert "\ufffd" in texts[1], "the undecodable byte was dropped rather than replaced"


def test_the_door_itself_stays_loud_by_default(tmp_path) -> None:
    """Every other caller must still hear about a byte it cannot decode."""
    script = tmp_path / "loud.sh"
    script.write_bytes(_UNDECODABLE)
    with pytest.raises(UnicodeDecodeError):
        read_file_text(script)
