"""#1543 Wave 3 red: the MCP app is a real wheel owning ``crawlutron-mcp``."""

from __future__ import annotations

import importlib.metadata
import tomllib

from tests._walk_primitives import discovered_files, import_roots
from tests.chokepoint_paths import REPO_ROOT

APP_DIR = REPO_ROOT / "apps/mcp"
DISTRIBUTION = "crawlutron-mcp-app"
IMPORT_NAME = "crawlutron_mcp_app"
SCRIPT = "crawlutron-mcp"
EXPECTED_TARGET = "crawlutron_mcp_app.__main__:main"


def _console_scripts() -> dict[str, str]:
    """Every console script the installed app wheel declares, as ``{name: target}``."""
    return {
        entry.name: entry.value
        for entry in importlib.metadata.distribution(DISTRIBUTION).entry_points
        if entry.group == "console_scripts"
    }


def test_the_mcp_app_wheel_owns_the_mcp_script() -> None:
    """`crawlutron-mcp` is the app's entry point, installed and declared."""
    assert _console_scripts().get(SCRIPT) == EXPECTED_TARGET


def test_the_manifest_declares_exactly_one_mcp_script_owner() -> None:
    """The source the next build reads: one app manifest declares the script."""
    from tests._walk_primitives import workspace_project

    assert workspace_project(APP_DIR).get("scripts") == {SCRIPT: EXPECTED_TARGET}


def test_the_mcp_app_wheel_ships_real_python() -> None:
    """A declaration-only stub is refused: the app ships its declared import root."""
    texts = discovered_files(APP_DIR, "pyproject.toml", include_content=True)
    table = tomllib.loads(texts[APP_DIR / "pyproject.toml"])
    wheel = table["tool"]["hatch"]["build"]["targets"]["wheel"]
    assert "bypass-selection" not in wheel, (
        "apps/mcp still bypasses wheel selection, so its wheel ships no code"
    )
    assert wheel.get("packages") == [f"src/{IMPORT_NAME}"]
    assert f"apps/mcp/src/{IMPORT_NAME}" in import_roots()


def test_the_mcp_app_script_target_resolves_to_a_callable() -> None:
    """The declared target names a module and attribute that exist."""
    module_name, _, attribute = EXPECTED_TARGET.partition(":")
    module = __import__(module_name, fromlist=["_"])
    assert callable(getattr(module, attribute, None))
