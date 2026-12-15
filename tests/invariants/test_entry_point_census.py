"""Every console script runs the environment census before it serves (#2275).

The roster is derived from each uv member's ``[project.scripts]``, so a new entry point
appears here without an edit and a door that skips the census reds by name.
"""

from __future__ import annotations

import ast
import importlib
import inspect
import logging
import sys
import tomllib
from collections.abc import Iterator

import pytest

from crawlutron.config import env_census
from scripts.walk_primitives import read_file_text
from utils.paths import workspace_package_dirs

#: The census door's own name: the call each entry point must make.
_CENSUS_CALL = "warn_unknown_env_names"


def console_entry_points() -> list[tuple[str, str, str, str]]:
    """``(member, script, module, entry)`` for every console script the workspace declares."""
    rows: list[tuple[str, str, str, str]] = []
    for member, directory in workspace_package_dirs().items():
        pyproject = directory / "pyproject.toml"
        if not pyproject.is_file():
            continue
        table = tomllib.loads(read_file_text(pyproject))
        scripts = table.get("project", {}).get("scripts")
        if not isinstance(scripts, dict):
            continue
        for script, target in scripts.items():
            module, _, entry = str(target).partition(":")
            rows.append((member, str(script), module, entry or "main"))
    return rows


def _calls_census(module_source: str, entry: str) -> bool:
    """Whether the named function in this module calls the census door."""
    for node in ast.walk(ast.parse(module_source)):
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)) and node.name == entry:
            return any(
                isinstance(call, ast.Call) and ast.unparse(call.func).split(".")[-1] == _CENSUS_CALL
                for call in ast.walk(node)
            )
    return False


@pytest.fixture
def _clean_process_state() -> Iterator[None]:
    """Reset the process-state registry so a published name or a count cannot leak."""
    from crawlutron.runtime.process_state import reset_all_process_state

    reset_all_process_state()
    yield
    reset_all_process_state()


def _missing_census(roster: list[tuple[str, str, str, str]]) -> list[str]:
    """The ``member:script -> module:entry`` rows whose door never calls the census."""
    return [
        f"{member}:{script} -> {module}:{entry}"
        for member, script, module, entry in roster
        if not _calls_census(inspect.getsource(importlib.import_module(module)), entry)
    ]


def test_every_console_script_runs_the_census():
    """Kills a door that never asks: deleting its census call reds this row by name."""
    roster = console_entry_points()
    assert roster, "the console-script roster derived nothing, so this gate would be hollow"
    missing = _missing_census(roster)
    assert not missing, "entry points that never run the census: " + ", ".join(missing)


def test_a_new_entry_point_that_skips_the_census_is_refused_by_name(
    tmp_path, monkeypatch: pytest.MonkeyPatch
):
    """Kills a roster pinned to today's three doors: a fourth script appears and is named."""
    rogue = tmp_path / "rogue"
    rogue.mkdir()
    (rogue / "pyproject.toml").write_text(
        '[project.scripts]\nrogue = "crawlutron.vocabulary.log_levels:consumer_log_level"\n',
        encoding="utf-8",
    )
    monkeypatch.setattr(sys.modules[__name__], "workspace_package_dirs", lambda: {"rogue": rogue})
    roster = console_entry_points()
    assert roster == [("rogue", "rogue", "crawlutron.vocabulary.log_levels", "consumer_log_level")]
    assert _missing_census(roster) == ["rogue:rogue -> crawlutron.vocabulary.log_levels:consumer_log_level"]


def test_the_census_names_a_typo_from_the_cli_door(
    monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture, _clean_process_state: None
):
    """Kills a census only the service door runs: the CLI process reports its own typo."""
    from crawlutron_cli import __main__ as cli

    monkeypatch.setenv("CRAWLUTRON_DEFAULT_TIMEOUT_SECOND", "7")
    with caplog.at_level(logging.WARNING):
        cli.main(["not-a-url"])
    assert "unknown_env_key for CRAWLUTRON_DEFAULT_TIMEOUT_SECOND" in caplog.text


def test_a_blank_passthrough_is_quiet(
    monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture, _clean_process_state: None
):
    """Kills an emptiness-blind census: an env file's ``KEY=`` line is a passthrough."""
    monkeypatch.setenv("CRAWLUTRON_UNSET_PASSTHROUGH", "")
    with caplog.at_level(logging.WARNING):
        env_census.warn_unknown_env_names()
    assert "unknown_env_key" not in caplog.text


def test_one_knob_is_named_once_however_many_doors_ask(
    caplog: pytest.LogCaptureFixture, _clean_process_state: None
):
    """Kills a census that reports per door: an entry point and a settings build are one boot."""
    environ = {"CRAWLUTRON_DEFAULT_TIMEOUT_SECOND": "7"}
    with caplog.at_level(logging.WARNING):
        env_census.warn_unknown_env_names(environ)
        env_census.warn_unknown_env_names(environ)
    assert caplog.text.count("unknown_env_key") == 1
