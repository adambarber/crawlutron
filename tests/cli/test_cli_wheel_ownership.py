"""The CLI wheel owns the ``crawlutron`` script and the REST wheel ships none.

Two doors: installed distribution metadata proves what an interpreter can launch;
the manifests prove what the next build ships (metadata lags a manifest edit).
"""

from __future__ import annotations

import importlib.metadata
from collections.abc import Mapping

from tests.chokepoint_paths import REPO_ROOT
from utils.paths import workspace_project

CLI = "crawlutron-cli"
REST = "crawlutron-rest"
COMMAND = "crawlutron"
EXPECTED = "crawlutron_cli.__main__:main"


def _console_scripts(distribution: str) -> dict[str, str]:
    """Every console script one installed wheel declares, as ``{name: target}``."""
    return {
        entry.name: entry.value
        for entry in importlib.metadata.distribution(distribution).entry_points
        if entry.group == "console_scripts"
    }


def _declared_scripts(project: str) -> Mapping[str, object]:
    """The ``[project.scripts]`` table one workspace member manifest declares."""
    scripts = workspace_project(REPO_ROOT / project).get("scripts")
    return scripts if isinstance(scripts, Mapping) else {}


def test_the_cli_wheel_owns_the_crawlutron_script() -> None:
    """`crawlutron` is the CLI wheel's entry point once apps/cli carries the code."""
    assert _console_scripts(CLI).get(COMMAND) == EXPECTED


def test_the_rest_wheel_ships_no_crawlutron_script() -> None:
    """REST is the service library: it must not keep a second CLI declaration."""
    assert COMMAND not in _console_scripts(REST)


def test_the_manifests_declare_exactly_one_cli_owner() -> None:
    """The source of truth the next build reads: one manifest declares the command, and
    it is the app. Installed metadata lags a manifest edit, so this half is separate."""
    assert _declared_scripts("apps/cli") == {COMMAND: EXPECTED}
    assert COMMAND not in _declared_scripts("packages/rest")
