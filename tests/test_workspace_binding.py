"""The invoked tree wins: member roots are derived, prepended, and guarded."""

from __future__ import annotations

import pathlib
import sys
import tomllib

from tests._walk_primitives import member_import_names, member_src_roots, prepend_member_roots
from tests.chokepoint_paths import REPO_ROOT


def test_member_roots_are_manifest_derived() -> None:
    expected = tuple(sorted(REPO_ROOT / member / "src" for member in _package_roots()))
    assert member_src_roots(REPO_ROOT) == expected


def test_member_import_names_cover_every_wheel_package() -> None:
    names = member_import_names(REPO_ROOT)
    assert "crawlutron" in names
    assert "crawlutron_sdk" in names
    assert "crawlutron_core" not in names


def test_invoked_tree_is_prepended_ahead_of_a_stale_entry(tmp_path: pathlib.Path) -> None:
    (tmp_path / "pyproject.toml").write_text('[tool.uv.workspace]\nmembers = ["packages/*"]\n')
    own = tmp_path / "packages" / "core" / "src"
    own.mkdir(parents=True)
    (tmp_path / "packages" / "core" / "pyproject.toml").write_text(
        '[project]\nname = "core"\nversion = "0.1.0"\n'
    )
    foreign = str(tmp_path / "foreign")
    search_path = [foreign]
    prepend_member_roots(tmp_path, search_path)
    assert search_path[0] == str(own)
    assert search_path[1:] == [foreign]


def test_the_session_guard_reports_a_foreign_module_origin() -> None:
    from tests import conftest

    impostor = pathlib.Path("/foreign/crawlutron/__init__.py")
    module = type(sys)("crawlutron")
    module.__file__ = str(impostor)
    original = sys.modules.get("crawlutron")
    sys.modules["crawlutron"] = module
    try:
        offenders = conftest._foreign_module_origins(REPO_ROOT)
        assert offenders == [("crawlutron", impostor)]
    finally:
        if original is None:
            del sys.modules["crawlutron"]
        else:
            sys.modules["crawlutron"] = original


def _hardstand_config() -> dict[str, object]:
    with (REPO_ROOT / "hardstand.toml").open("rb") as handle:
        return tomllib.load(handle)


def test_setup_creates_a_workspace_local_venv() -> None:
    setup = _hardstand_config()["setup"]
    assert isinstance(setup, list)
    names = {step["name"] for step in setup}
    assert "sync-venv" in names
    assert "link-venv" not in names
    assert "bind-workspace-tree" not in names
    sync = next(step for step in setup if step["name"] == "sync-venv")
    assert "rm .venv" in sync["run"]
    assert "uv sync --frozen --extra dev" in sync["run"]


def test_shell_action_sees_the_workspace_pythonpath() -> None:
    actions = _hardstand_config()["actions"]
    assert isinstance(actions, list)
    shell = next(action for action in actions if action["name"] == "shell")
    assert {"PATH", "PYTHONPATH"} <= set(shell["env"])


def test_declared_pythonpath_is_the_manifest_member_src_set() -> None:
    """The workspace env's PYTHONPATH equals the manifest-derived member src roots.

    A hand-kept list drifts from the manifest; one equality pins both directions.
    """
    env = _hardstand_config()["env"]
    assert isinstance(env, dict)
    declared = str(env["PYTHONPATH"]).split(":")
    derived = [root.relative_to(REPO_ROOT).as_posix() for root in member_src_roots(REPO_ROOT)]
    assert sorted(declared) == sorted(derived)


def test_every_action_names_every_declared_env_key() -> None:
    """A declared key reaches a child only when its action names it.

    hardstand's own check is global (one reader is enough), so a single action
    dropping the key is silent: that child falls back to the 60 s default.
    """
    assert _env_key_offenders(_hardstand_config()) == []


def test_an_action_that_drops_a_declared_key_is_named() -> None:
    config = _hardstand_config()
    first = _first_action(config)
    first["env"] = [key for key in _named_keys(first) if key != "GATE_FANOUT_WALL_SECONDS"]
    assert _env_key_offenders(config) == [f"{first['name']} omits GATE_FANOUT_WALL_SECONDS"]


def test_an_action_naming_an_undeclared_key_is_named() -> None:
    config = _hardstand_config()
    first = _first_action(config)
    first["env"] = [*_named_keys(first), "UNRESOLVED_KEY"]
    assert _env_key_offenders(config) == [f"{first['name']} names undeclared UNRESOLVED_KEY"]


def test_the_gate_fanout_wall_is_a_two_sided_band() -> None:
    env = _hardstand_config()["env"]
    assert isinstance(env, dict)
    wall = float(str(env["GATE_FANOUT_WALL_SECONDS"]))
    assert 120.0 <= wall <= 600.0, (
        f"{wall}s is outside the band: below it a loaded battery dies, above it the wall is off"
    )


def _first_action(config: dict[str, object]) -> dict[str, object]:
    actions = config["actions"]
    assert isinstance(actions, list)
    return actions[0]


def _env_key_offenders(config: dict[str, object]) -> list[str]:
    env = config["env"]
    actions = config["actions"]
    assert isinstance(env, dict)
    assert isinstance(actions, list)
    declared = {str(key) for key in env}
    offenders: list[str] = []
    for action in actions:
        assert isinstance(action, dict)
        named = set(_named_keys(action))
        offenders.extend(f"{action['name']} omits {key}" for key in sorted(declared - named))
        offenders.extend(f"{action['name']} names undeclared {key}" for key in sorted(named - declared))
    return offenders


def _named_keys(action: dict[str, object]) -> list[str]:
    names = action["env"]
    assert isinstance(names, list)
    return [str(name) for name in names]


def _package_roots() -> tuple[str, ...]:
    from tests._walk_primitives import package_roots

    return package_roots()
