"""The committed reader manifest is the live walk, and the walk is the one derivation (#2275).

The gate re-renders through the door production imports, so a stale manifest reds here rather
than letting the settings parser trust a key no reader consumes.
"""

from __future__ import annotations

from crawlutron.config.env_reader_keys import DRIFT_VERDICT, RECOGNIZED_ENV_NAMES
from scripts import env_knob_walk
from scripts.env_knob_walk import DOC, app_consumed_names, render
from scripts.walk_primitives import read_file_text


def test_the_committed_manifest_is_the_live_render():
    """Kills a hand-edited manifest: the file must equal what the walk renders now."""
    assert read_file_text(DOC) == render(), DRIFT_VERDICT


def test_the_live_render_names_every_consumed_key():
    """Kills a manifest that lost a name the walk still finds."""
    assert set(RECOGNIZED_ENV_NAMES) == set(app_consumed_names())


def test_the_manifest_names_only_knobs():
    """Kills a walk that picks up unrelated strings, or one that finds nothing at all."""
    assert RECOGNIZED_ENV_NAMES
    assert all(name.startswith("CRAWLUTRON_") for name in RECOGNIZED_ENV_NAMES)


def test_the_drift_compare_bites_a_stale_manifest(tmp_path, monkeypatch, capsys):
    """Kills a compare that reads the file it guards: a stale copy must print the verdict."""
    stale = tmp_path / "env_reader_keys.py"
    stale.write_text("RECOGNIZED_ENV_NAMES = frozenset()\n", encoding="utf-8")
    monkeypatch.setattr(env_knob_walk, "DOC", stale)
    assert env_knob_walk.main([]) == 1
    assert DRIFT_VERDICT in capsys.readouterr().out


def test_the_render_mode_repairs_the_manifest(tmp_path, monkeypatch):
    """Kills a repair mode that reports success without writing the live render."""
    stale = tmp_path / "env_reader_keys.py"
    stale.write_text("RECOGNIZED_ENV_NAMES = frozenset()\n", encoding="utf-8")
    monkeypatch.setattr(env_knob_walk, "DOC", stale)
    assert env_knob_walk.main(["--render"]) == 0
    assert read_file_text(stale) == render()
    assert env_knob_walk.main([]) == 0
