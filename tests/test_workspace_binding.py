"""The invoked tree wins: member roots are derived, prepended, and guarded."""

from __future__ import annotations

import pathlib
import sys
import tomllib

import pytest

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
    env = _env(_hardstand_config())
    assert isinstance(env, dict)
    declared = str(env["PYTHONPATH"]).split(":")
    derived = [root.relative_to(REPO_ROOT).as_posix() for root in member_src_roots(REPO_ROOT)]
    assert sorted(declared) == sorted(derived)


def test_every_action_names_every_declared_env_key() -> None:
    """A declared key reaches a child only when its action names it.

    hardstand's own check is global (one reader is enough), so a single action
    dropping the key is silent: that child falls back to the 60 s default.
    """
    config = _hardstand_config()
    assert _env(config), "hardstand.toml declares no [env] keys"
    assert _actions(config), "hardstand.toml declares no [[actions]]"
    assert _env_key_offenders(config) == []


def test_an_action_that_drops_a_declared_key_is_named() -> None:
    config = _hardstand_config()
    first = _first_action(config)
    first["env"] = [key for key in _named_keys(first) if key != "GATE_FANOUT_WALL_SECONDS"]
    assert _env_key_offenders(config) == [f"hardstand.toml: {first['name']} omits GATE_FANOUT_WALL_SECONDS"]


def test_an_action_naming_an_undeclared_key_is_named() -> None:
    config = _hardstand_config()
    first = _first_action(config)
    first["env"] = [*_named_keys(first), "UNRESOLVED_KEY"]
    assert _env_key_offenders(config) == [f"hardstand.toml: {first['name']} names undeclared UNRESOLVED_KEY"]


def test_the_gate_fanout_wall_is_a_two_sided_band() -> None:
    wall = _wall_seconds(_hardstand_config())
    assert 120.0 <= wall <= 600.0, (
        f"hardstand.toml: {wall:g}s is outside 120..600: below it a loaded battery "
        "(measured 70-100s) dies, above it the wall outlives the actions it bounds"
    )


def test_the_wall_fires_before_the_budget_of_every_action_that_starts_a_gate() -> None:
    """The fan-out wall must be the INNER bound of the actions that run hooks.

    A budget shorter than the wall kills the whole action first, so the wall's
    wall-vs-died diagnostic never prints and the constant is inert there.
    """
    assert _wall_offenders(_hardstand_config()) == []


def test_a_drifted_marker_list_is_reported_as_drift_not_a_clean_sweep() -> None:
    """Marker drift and a below-wall budget are different failures, told apart."""
    config = _hardstand_config()
    for action in _actions(config):
        action["run"] = "true"
    with pytest.raises(AssertionError, match="marker list has drifted"):
        _chain_actions(config)


def test_an_action_budget_below_the_wall_is_named() -> None:
    config = _hardstand_config()
    for action in _chain_actions(config):
        action["timeout"] = "60s"
    wall = _wall_seconds(config)
    expected = [
        f"hardstand.toml: {action['name']} budget 60s is not above the {wall:g}s fan-out wall"
        for action in _chain_actions(config)
    ]
    assert _wall_offenders(config) == expected


def test_an_unquoted_action_budget_is_refused() -> None:
    """A bare TOML int is invalid for hardstand's schema; coercion hid it."""
    for action in _chain_actions(_hardstand_config()):
        action["timeout"] = 480
        expected = f"hardstand.toml: {action['name']} timeout must be a quoted string"
        with pytest.raises(AssertionError, match=expected):
            _timeout_seconds(action)


def test_a_non_numeric_action_budget_is_refused() -> None:
    for action in _chain_actions(_hardstand_config()):
        action["timeout"] = "abc"
        expected = f"hardstand.toml: {action['name']} timeout abc is not a number"
        with pytest.raises(AssertionError, match=expected):
            _timeout_seconds(action)


def test_a_config_without_env_declares_no_env_keys() -> None:
    config = _hardstand_config()
    del config["env"]
    with pytest.raises(AssertionError, match=r"declares no \[env\] keys"):
        _env_key_offenders(config)


def test_a_config_without_actions_declares_no_actions() -> None:
    config = _hardstand_config()
    del config["actions"]
    with pytest.raises(AssertionError, match=r"declares no \[\[actions\]\]"):
        _wall_offenders(config)


def test_an_unquoted_wall_is_refused() -> None:
    config = _hardstand_config()
    _env(config)["GATE_FANOUT_WALL_SECONDS"] = 420
    with pytest.raises(AssertionError, match="must be a quoted string"):
        _wall_seconds(config)


def _hardstand_config() -> dict[str, object]:
    with (REPO_ROOT / "hardstand.toml").open("rb") as handle:
        return tomllib.load(handle)


def _env(config: dict[str, object]) -> dict[str, object]:
    env = config.get("env")
    assert isinstance(env, dict), "hardstand.toml declares no [env] keys"
    return env


def _actions(config: dict[str, object]) -> list[dict[str, object]]:
    actions = config.get("actions")
    assert isinstance(actions, list), "hardstand.toml declares no [[actions]]"
    return [action for action in actions if isinstance(action, dict)]


def _first_action(config: dict[str, object]) -> dict[str, object]:
    return _actions(config)[0]


def _wall_seconds(config: dict[str, object]) -> float:
    raw = _env(config)["GATE_FANOUT_WALL_SECONDS"]
    assert isinstance(raw, str), (
        f"hardstand.toml: GATE_FANOUT_WALL_SECONDS must be a quoted string, not {type(raw).__name__}"
    )
    return float(raw)


def _timeout_seconds(action: dict[str, object]) -> float:
    raw = action.get("timeout")
    assert isinstance(raw, str), (
        f"hardstand.toml: {action['name']} timeout must be a quoted string, not {type(raw).__name__}"
    )
    try:
        return float(raw.removesuffix("s"))
    except ValueError:
        message = f"hardstand.toml: {action['name']} timeout {raw} is not a number of seconds"
        raise AssertionError(message) from None


def _starts_hook_chain(action: dict[str, object]) -> bool:
    run = str(action["run"])
    return any(marker in run for marker in _HOOK_CHAIN_MARKERS)


def _chain_actions(config: dict[str, object]) -> list[dict[str, object]]:
    chain = [action for action in _actions(config) if _starts_hook_chain(action)]
    assert chain, "no action starts the hook chain: the marker list has drifted"
    return chain


def _wall_offenders(config: dict[str, object]) -> list[str]:
    wall = _wall_seconds(config)
    return [
        f"hardstand.toml: {action['name']} budget {_timeout_seconds(action):g}s is not "
        f"above the {wall:g}s fan-out wall"
        for action in _actions(config)
        if _starts_hook_chain(action) and not wall < _timeout_seconds(action)
    ]


def _env_key_offenders(config: dict[str, object]) -> list[str]:
    declared = {str(key) for key in _env(config)}
    offenders: list[str] = []
    for action in _actions(config):
        named = set(_named_keys(action))
        offenders.extend(f"hardstand.toml: {action['name']} omits {key}" for key in sorted(declared - named))
        offenders.extend(
            f"hardstand.toml: {action['name']} names undeclared {key}" for key in sorted(named - declared)
        )
    return offenders


def _named_keys(action: dict[str, object]) -> list[str]:
    names = action["env"]
    assert isinstance(names, list)
    return [str(name) for name in names]


_HOOK_CHAIN_MARKERS = ("pre-commit run", "git commit", "refresh_branch.sh")


def _package_roots() -> tuple[str, ...]:
    from tests._walk_primitives import package_roots

    return package_roots()
