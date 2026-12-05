"""The fan-out wall has one owner: scripts/gate, the door every hook runs through.

hardstand actions must budget above that door default, and the number must never
return to hardstand.toml.
"""

from __future__ import annotations

import os
import pathlib
import re
import tomllib

import pytest
import yaml

from scripts import gate_fanout
from scripts.gate_fanout import ENGINE_MODULE
from tests._gate_script_harness import gate_env
from tests._subprocess_helpers import run_cmd
from tests._walk_primitives import member_src_roots, read_file_text
from tests.chokepoint_paths import REPO_ROOT

CONFIG_PATH = REPO_ROOT / "hardstand.toml"
DOOR_PATH = REPO_ROOT / "scripts" / "gate"
ENGINE_PATH = REPO_ROOT / "scripts" / "gate_fanout.py"
HOOK_CONFIG_PATH = REPO_ROOT / ".pre-commit-config.yaml"
WALL_KEY = "GATE_FANOUT_WALL_SECONDS"

#: The actions that reach scripts/gate_fanout, pinned as a literal so the roster
#: derivation cannot agree with itself: a new chain action reds this before it runs.
_EXPECTED_CHAIN_ACTIONS = frozenset({"commit", "gates", "lint", "publish", "refresh", "typecheck"})

_DURATION = re.compile(r"^(\d+(?:\.\d+)?)(ms|s|m|h)$")
_DURATION_SECONDS = {"ms": 0.001, "s": 1.0, "m": 60.0, "h": 3600.0}
_TOKENS = re.compile(r"[^\s\"';|&()<>]+")
_PRE_COMMIT_RUN = re.compile(r"pre-commit\s+run\b")
_GIT_COMMIT = re.compile(r"(?:^|[^\w-])git\s+commit\b")
_COMMIT_HOOK_TYPES = ("pre-commit", "commit-msg")
_WALL_PRINT = 'printf %s "${GATE_FANOUT_WALL_SECONDS}"'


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
    declared = str(env["PYTHONPATH"]).split(":")
    derived = [root.relative_to(REPO_ROOT).as_posix() for root in member_src_roots(REPO_ROOT)]
    assert sorted(declared) == sorted(derived)


def test_the_door_defaults_the_wall_and_a_caller_override_wins() -> None:
    """Absent the key the door exports 420s; a caller's value still wins.

    Deleting the export leaves the default empty; hardcoding 420 reds the override.
    """
    assert _door_wall() == "420"
    assert _door_wall(**{WALL_KEY: "100"}) == "100"


def test_an_ambient_wall_override_never_reaches_the_door(monkeypatch: pytest.MonkeyPatch) -> None:
    """The harness supplies nothing it asserts: an ambient key must not win.

    AGENTS.md's sanctioned commit form exports the key, so a leaking environment
    made the default check pass without the door's own export.
    """
    monkeypatch.setenv(WALL_KEY, "900")
    assert _door_wall() == "420"


def test_any_gate_named_variable_is_ambient_state_the_harness_drops(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The strip is by namespace, not by one key.

    Two probes: one inside the wall key's own family and one outside it, so a
    strip narrowed to ``GATE_FANOUT_`` cannot pass by matching the first only.
    """
    for probe in ("GATE_FANOUT_PROBE", "GATE_PROBE", "UNRELATED_KNOB"):
        monkeypatch.setenv(probe, "7")
    environment = gate_env()
    assert "GATE_FANOUT_PROBE" not in environment
    assert "GATE_PROBE" not in environment
    assert environment["UNRELATED_KNOB"] == "7"


def test_the_harness_never_inherits_the_suite_own_names(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """REPO and friends describe the suite's target, so an ambient one must not win."""
    names = ("REPO", "OPENCODE_DB", "LANE_TARGET", "OPENCODE_STATE_DIR")
    for name in names:
        monkeypatch.setenv(name, "leaked")
    environment = gate_env()
    assert [name for name in names if name in environment] == []


def test_the_door_and_the_engine_declare_the_same_default() -> None:
    """One fact, one value: a direct engine invocation must not fall back to 60s."""
    door = re.search(r"GATE_FANOUT_WALL_SECONDS:-(\d+)", read_file_text(DOOR_PATH))
    engine = re.search(r'GATE_FANOUT_WALL_SECONDS", "(\d+)"', read_file_text(ENGINE_PATH))
    assert door is not None and engine is not None
    assert door.group(1) == engine.group(1), (
        f"scripts/gate defaults the wall to {door.group(1)}s but scripts/gate_fanout.py "
        f"falls back to {engine.group(1)}s: a path that bypasses the door gets the other value"
    )


def test_the_shipped_roster_budgets_sit_above_the_wall() -> None:
    """The live config, not a mutated copy: a roster budget at or under the wall is named here.

    Every other wall test mutates a copy, so without this row an action lowered
    below the wall survives unless some unrelated test happens to notice.
    """
    assert _wall_offenders(_hardstand_config()) == []


def test_the_wall_never_returns_to_the_hardstand_config() -> None:
    """scripts/gate is the wall's one owner; a second declaration was the #1956 defect."""
    assert WALL_KEY not in _config_source()


def test_the_roster_is_pinned_to_the_shipped_actions() -> None:
    """Kills the narrowed-derivation mutant: a predicate keyed to one spelling
    (``pre-commit run --all-files``) stops seeing ``lint`` and ``typecheck``,
    which run a single hook by id, and the budget test would then pass vacuously."""
    assert set(_chain_actions(_hardstand_config())) == _EXPECTED_CHAIN_ACTIONS


def test_a_hook_the_engine_fans_out_but_no_action_starts_is_named() -> None:
    """Dropping the actions that run the whole pre-commit stage must name the
    hooks left unbound, never read as a smaller-but-clean roster."""
    config = _hardstand_config()
    for action in _actions(config):
        if action["name"] in {"commit", "gates", "publish", "refresh"}:
            action["run"] = "true"
    with pytest.raises(AssertionError, match="no action's git hook starts them"):
        _chain_actions(config)


def test_a_selected_hook_the_engine_does_not_fan_out_is_named() -> None:
    """A `pre-commit run <id>` line naming a hook outside the fan-out means the
    action's budget bounds nothing the engine runs, so it must be refused."""
    config = _hardstand_config()
    _named(config, "lint")["run"] = ".venv/bin/pre-commit run not-a-fanned-out-hook --all-files"
    with pytest.raises(AssertionError, match="does not fan out"):
        _chain_actions(config)


def test_an_action_budget_below_the_wall_is_named() -> None:
    config = _hardstand_config()
    for name in _chain_actions(config):
        _named(config, name)["timeout"] = "60s"
    wall = _wall_seconds()
    expected = [
        f"hardstand.toml: {name} budget 60s is not above the {wall:g}s fan-out wall"
        for name in sorted(_chain_actions(config))
    ]
    assert _wall_offenders(config) == expected


def test_a_budget_equal_to_the_wall_is_an_offender() -> None:
    """The rule is "must be ABOVE the wall", so a `<=` mutant must red here."""
    config = _hardstand_config()
    wall = _wall_seconds()
    _named(config, "typecheck")["timeout"] = f"{wall:g}s"
    assert _wall_offenders(config) == [
        f"hardstand.toml: typecheck budget {wall:g}s is not above the {wall:g}s fan-out wall"
    ]


def test_a_roster_that_binds_no_action_is_refused() -> None:
    """A config whose actions run no hooks must say so, not sweep clean."""
    config = _hardstand_config()
    for action in _actions(config):
        action["run"] = "true"
    with pytest.raises(AssertionError, match="the wall would bound nothing"):
        _chain_actions(config)


def test_an_unquoted_action_budget_is_refused() -> None:
    """A bare TOML int is invalid for hardstand's schema; coercion hid it."""
    for name in _chain_actions(_hardstand_config()):
        action = _named(_hardstand_config(), name)
        action["timeout"] = 480
        expected = f"hardstand.toml: {name} timeout must be a quoted string"
        with pytest.raises(AssertionError, match=expected):
            _timeout_seconds(action)


def test_a_non_numeric_action_budget_is_refused() -> None:
    for name in _chain_actions(_hardstand_config()):
        action = _named(_hardstand_config(), name)
        action["timeout"] = "abc"
        expected = f"hardstand.toml: {name} timeout abc is not a number of seconds"
        with pytest.raises(AssertionError, match=expected):
            _timeout_seconds(action)


def test_a_config_without_actions_declares_no_actions() -> None:
    config = _hardstand_config()
    del config["actions"]
    with pytest.raises(AssertionError, match=r"declares no \[\[actions\]\]"):
        _wall_offenders(config)


def test_an_empty_actions_table_declares_no_actions() -> None:
    """An empty roster returned [] and passed; it must be refused instead."""
    config = _hardstand_config()
    config["actions"] = []
    with pytest.raises(AssertionError, match=r"declares no \[\[actions\]\]"):
        _wall_offenders(config)


def _door_wall(**overrides: str) -> str:
    """The wall value the door exports; the door is exec'd, never run through ``run_gate``.

    ``run_gate`` prepends bash, which would hide a wrong shebang or a lost exec bit.
    """
    completed = run_cmd([str(DOOR_PATH), "sh", "-c", _WALL_PRINT], cwd=REPO_ROOT, env=gate_env(**overrides))
    assert completed.returncode == 0, f"scripts/gate exited {completed.returncode}: {completed.stderr}"
    return completed.stdout


def test_the_door_names_its_own_interpreter_and_stays_executable() -> None:
    """Exec the door, so its shebang decides the shell and ``/bin/sh`` reds CI.

    macOS ``/bin/sh`` is bash and passed here; Ubuntu's is dash, which refuses
    ``set -o pipefail`` with exit 2.
    """
    assert read_file_text(DOOR_PATH).splitlines()[0] == "#!/usr/bin/env bash"
    assert os.access(DOOR_PATH, os.X_OK), "scripts/gate must be executable; the tests exec it directly"


def _hardstand_config() -> dict[str, object]:
    with CONFIG_PATH.open("rb") as handle:
        return tomllib.load(handle)


def _config_source() -> str:
    """The config's text through one read door, so a message can cite a line."""
    return read_file_text(CONFIG_PATH)


def _where(needle: str) -> str:
    """``hardstand.toml:<line>`` for the first line starting with ``needle``."""
    for number, text in enumerate(_config_source().splitlines(), 1):
        if text.strip().startswith(needle):
            return f"hardstand.toml:{number}"
    return "hardstand.toml"


def _env(config: dict[str, object]) -> dict[str, object]:
    env = config.get("env")
    assert isinstance(env, dict) and env, (
        f"{_where('[env]')}: declares no [env] keys; hardstand forwards only a declared "
        "key an action names, so nothing reaches a child"
    )
    return env


def _actions(config: dict[str, object]) -> list[dict[str, object]]:
    actions = config.get("actions")
    assert isinstance(actions, list) and actions, (
        f"{_where('[[actions]]')}: declares no [[actions]]; an empty roster would pass "
        "every wall check vacuously"
    )
    return [action for action in actions if isinstance(action, dict)]


def _named(config: dict[str, object], name: str) -> dict[str, object]:
    found = [action for action in _actions(config) if action.get("name") == name]
    assert len(found) == 1, f"{_where(f'name = "{name}"')}: expected one {name} action, found {len(found)}"
    return found[0]


def _seconds(raw: object, name: str) -> float:
    """A quoted duration as seconds; anything else is named, never a bare ValueError."""
    assert isinstance(raw, str), (
        f"hardstand.toml: {name} timeout must be a quoted string, not {type(raw).__name__}"
    )
    match = _DURATION.match(raw)
    if match is None:
        raise AssertionError(f"hardstand.toml: {name} timeout {raw} is not a number of seconds")
    return float(match.group(1)) * _DURATION_SECONDS[match.group(2)]


def _timeout_seconds(action: dict[str, object]) -> float:
    return _seconds(action.get("timeout"), str(action["name"]))


def _wall_seconds() -> float:
    return float(_door_wall())


def _hook_blocks() -> list[dict[str, object]]:
    document = yaml.safe_load(read_file_text(HOOK_CONFIG_PATH))
    return [dict(hook) for repo in document["repos"] for hook in repo.get("hooks", ())]


def _engine_ids() -> frozenset[str]:
    """The hook ids the fan-out engine itself parses, from its own live code."""
    return frozenset(gate_fanout._gate_argv())


def _stages_by_hook() -> dict[str, frozenset[str]]:
    """Git hook types that run each hook the engine fans out."""
    engine = _engine_ids()
    stages: dict[str, frozenset[str]] = {}
    for hook in _hook_blocks():
        hook_id = str(hook["id"])
        entry = str(hook.get("entry", ""))
        if hook_id not in engine or ENGINE_MODULE not in entry:
            continue
        declared = hook.get("stages")
        stages[hook_id] = (
            frozenset(map(str, declared)) if isinstance(declared, list) else frozenset({"pre-commit"})
        )
    return stages


def _command_texts(run: str) -> list[str]:
    """The action's own command line plus every repo shell script it reaches.

    A wrapper such as scripts/refresh_branch.sh runs git and pre-commit for the
    caller, so reading only the action's line would miss the chain it starts.
    """
    texts = [run]
    seen: set[pathlib.Path] = set()
    index = 0
    while index < len(texts):
        for token in _TOKENS.findall(texts[index]):
            script = REPO_ROOT / token
            if (token.endswith(".sh") or token.startswith("scripts/")) and script.is_file():
                if script not in seen:
                    seen.add(script)
                    texts.append(read_file_text(script, errors="replace"))
        index += 1
    return texts


def _hook_types(texts: list[str]) -> frozenset[str]:
    """Git hook types one action's commands run, from the git verbs it executes.

    A pre-push hook does not exec the fan-out engine -- its children are the
    read-only coverage doors -- so a push-only action starts no fan-out hook.
    """
    found: set[str] = set()
    for text in texts:
        if _GIT_COMMIT.search(text):
            found.update(_COMMIT_HOOK_TYPES)
    return frozenset(found)


def _pre_commit_starts(texts: list[str], stages: dict[str, frozenset[str]], name: str) -> frozenset[str]:
    """The hooks one action's ``pre-commit run`` lines start.

    ``--all-files`` selects the whole pre-commit stage; a bare id selects one hook.
    """
    started: set[str] = set()
    for text in texts:
        for match in _PRE_COMMIT_RUN.finditer(text):
            tail = text[match.end() :]
            line = tail.splitlines()[0] if tail else ""
            named = {token for token in _TOKENS.findall(line) if not token.startswith("-")}
            unknown = sorted(named - set(stages))
            assert not unknown, (
                f"{_where(f'name = "{name}"')}: {name} names {unknown} on a pre-commit run "
                f"line, which {ENGINE_MODULE} does not fan out, so no budget bounds it"
            )
            started.update(
                named or {hook_id for hook_id, declared in stages.items() if "pre-commit" in declared}
            )
    return frozenset(started)


def _chain_actions(config: dict[str, object]) -> dict[str, frozenset[str]]:
    """Every action that starts a fan-out hook, with the hooks it starts.

    The roster is derived from the hook config and each action's own commands;
    it is never a second substring filter over a hand-kept marker list.
    """
    stages = _stages_by_hook()
    roster: dict[str, frozenset[str]] = {}
    for action in _actions(config):
        name = str(action["name"])
        texts = _command_texts(str(action.get("run", "")))
        started = _pre_commit_starts(texts, stages, name)
        for hook_type in _hook_types(texts):
            started |= frozenset(hook_id for hook_id, declared in stages.items() if hook_type in declared)
        if started:
            roster[name] = started
    assert roster, (
        f"{_where('[[actions]]')}: no action runs a git hook or a pre-commit command, so "
        "the wall would bound nothing"
    )
    missing = sorted(set(stages) - set().union(*roster.values()))
    assert not missing, (
        f"{_where('[[actions]]')}: the engine fans out {missing}, but no action's git hook "
        "starts them, so those children would run outside every budget"
    )
    return roster


def _wall_offenders(config: dict[str, object]) -> list[str]:
    """Every chain action whose budget is not strictly above the fan-out wall."""
    roster = _chain_actions(config)
    wall = _wall_seconds()
    offenders: list[str] = []
    for name in sorted(roster):
        budget = _timeout_seconds(_named(config, name))
        if not wall < budget:
            offenders.append(
                f"hardstand.toml: {name} budget {budget:g}s is not above the {wall:g}s fan-out wall"
            )
    return offenders
