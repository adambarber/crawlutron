"""The committed reader manifest is the live walk, and the walk is the one derivation (#2275).

The gate re-renders through the door production imports, so a stale manifest reds here rather
than letting the settings parser trust a key no reader consumes.
"""

from __future__ import annotations

import ast
import re
from pathlib import Path

import pytest

from crawlutron.config.env_reader_keys import DRIFT_VERDICT, RECOGNIZED_ENV_NAMES
from scripts import env_knob_walk
from scripts.env_knob_walk import DOC, consumed_names, render
from scripts.walk_primitives import read_file_text
from utils.paths import REPO_ROOT


def test_the_committed_manifest_is_the_live_render():
    """Kills a hand-edited manifest, including one that lost a name the walk still finds."""
    assert read_file_text(DOC) == render(), DRIFT_VERDICT


def test_the_manifest_names_only_knobs():
    """Kills a walk that picks up unrelated strings, or one that finds nothing at all."""
    assert RECOGNIZED_ENV_NAMES
    assert all(name.startswith("CRAWLUTRON_") for name in RECOGNIZED_ENV_NAMES)


def _stale_manifest(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """A stale reader-keys copy repointed as the walker's DOC, returned for the caller."""
    stale = tmp_path / "env_reader_keys.py"
    stale.write_text("RECOGNIZED_ENV_NAMES = frozenset()\n", encoding="utf-8")
    monkeypatch.setattr(env_knob_walk, "DOC", stale)
    return stale


def test_the_drift_compare_bites_a_stale_manifest(tmp_path, monkeypatch, capsys):
    """Kills a compare that reads the file it guards: a stale copy must print the verdict."""
    _stale_manifest(tmp_path, monkeypatch)
    assert env_knob_walk.main([]) == 1
    assert DRIFT_VERDICT in capsys.readouterr().out


def test_the_render_mode_repairs_the_manifest(tmp_path, monkeypatch):
    """Kills a repair mode that reports success without writing the live render."""
    stale = _stale_manifest(tmp_path, monkeypatch)
    assert env_knob_walk.main(["--render"]) == 0
    assert read_file_text(stale) == render()
    assert env_knob_walk.main([]) == 0


#: A module reading a knob through the two raw forms, plus the shapes that must stay unseen.
_RAW_READERS = '''
import os

A = os.getenv("CRAWLUTRON_FROM_GETENV")
B = os.environ["CRAWLUTRON_FROM_SUBSCRIPT"]
C = os.getenv("NOT_A_KNOB")
D = "CRAWLUTRON_A_DOCSTRING_LINE"


def f() -> None:
    """A docstring is not a read."""
'''


def test_the_raw_env_forms_are_readers_seen_only_where_they_are_read():
    """Kills a walk narrowed to ``config.env``: the ``getenv`` and subscript arms must both bite.

    The last two synthetic lines kill a walk that takes every knob-shaped string.
    """
    found = consumed_names([(REPO_ROOT / "synthetic.py", ast.parse(_RAW_READERS))])
    assert found == {"CRAWLUTRON_FROM_GETENV", "CRAWLUTRON_FROM_SUBSCRIPT"}


def _documented_knobs() -> set[str]:
    """Every ``CRAWLUTRON_*`` name ``.env.example`` documents."""
    text = read_file_text(REPO_ROOT / ".env.example")
    return set(re.findall(r"^\s*(CRAWLUTRON_[A-Z0-9_]+)=", text, flags=re.MULTILINE))


def test_every_documented_knob_is_one_a_reader_consumes():
    """Kills a documented knob the census would report as unknown on every boot.

    Mutant: document a name no reader passes to an env door and this row reds, which is
    the claim ``.env.example`` makes when it says this file and the manifest cannot disagree.
    """
    assert _documented_knobs() <= set(RECOGNIZED_ENV_NAMES), "documented but not consumed: " + ", ".join(
        sorted(_documented_knobs() - RECOGNIZED_ENV_NAMES)
    )
