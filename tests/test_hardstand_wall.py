"""hardstand.toml binds the wall: every action that starts the fan-out is bounded.

The roster is derived from .pre-commit-config.yaml and each action's commands,
never from a hand-kept marker list the budget check then filters with again.
"""

from __future__ import annotations

import pathlib
import re
import tomllib

import pytest
import yaml

from scripts import gate_fanout
from scripts.gate_fanout import ENGINE_MODULE
from tests._walk_primitives import member_src_roots
from tests.chokepoint_paths import REPO_ROOT

CONFIG_PATH = REPO_ROOT / "hardstand.toml"
HOOK_CONFIG_PATH = REPO_ROOT / ".pre-commit-config.yaml"
WALL_KEY = "GATE_FANOUT_WALL_SECONDS"

#: The actions that reach scripts/gate_fanout, pinned as a literal so the roster
#: derivation cannot agree with itself: a new chain action reds this before it runs.
_EXPECTED_CHAIN_ACTIONS = frozenset({"commit", "gates", "lint", "publish", "refresh", "typecheck"})

_NUMBER = re.compile(r"^\d+(?:\.\d+)?$")
_DURATION = re.compile(r"^(\d+(?:\.\d+)?)(ms|s|m|h)$")
_DURATION_SECONDS = {"ms": 0.001, "s": 1.0, "m": 60.0, "h": 3600.0}
_TOKENS = re.compile(r"[^\s\"';|&()<>]+")
_PRE_COMMIT_RUN = re.compile(r"pre-commit\s+run\b")
_GIT_COMMIT = re.compile(r"(?:^|[^\w-])git\s+commit\b")
_GIT_PUSH = re.compile(r"(?:^|[^\w-])git\s+push\b")
_HOOK_TYPES = {"commit": ("pre-commit", "commit-msg"), "push": ("pre-push",)}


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


def test_every_action_names_every_declared_env_key() -> None:
    """A declared key reaches a child only when its action names it.

    hardstand's own check is global (one reader is enough), so a single action
    dropping the key is silent: that child falls back to the 60 s default.
    """
    config = _hardstand_config()
    assert _env(config)
    assert _actions(config)
    assert _env_key_offenders(config) == []


def test_an_action_that_drops_a_declared_key_is_named() -> None:
    config = _hardstand_config()
    first = _first_action(config)
    first["env"] = [key for key in _named_keys(first) if key != WALL_KEY]
    assert _env_key_offenders(config) == [f"hardstand.toml: {first['name']} omits {WALL_KEY}"]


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


def test_the_roster_is_pinned_to_the_shipped_actions() -> None:
    """Kills the narrowed-derivation mutant: a predicate keyed to one spelling
    (``pre-commit run --all-files``) stops seeing ``lint`` and ``typecheck``,
    which run a single hook by id, and the budget test would then pass vacuously."""
    assert set(_chain_actions(_hardstand_config())) == _EXPECTED_CHAIN_ACTIONS


def test_every_hook_the_engine_fans_out_is_started_by_a_bounded_action() -> None:
    """Every fan-out hook must be reached by an action whose budget is checked,
    or its children run with no ceiling an action can report against."""
    started = set().union(*_chain_actions(_hardstand_config()).values())
    assert started == set(_engine_ids())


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
    wall = _wall_seconds(config)
    expected = [
        f"hardstand.toml: {name} budget 60s is not above the {wall:g}s fan-out wall"
        for name in sorted(_chain_actions(config))
    ]
    assert _wall_offenders(config) == expected


def test_a_budget_equal_to_the_wall_is_an_offender() -> None:
    """The rule is "must be ABOVE the wall", so a `<=` mutant must red here."""
    config = _hardstand_config()
    wall = _wall_seconds(config)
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


def test_a_config_without_env_declares_no_env_keys() -> None:
    config = _hardstand_config()
    del config["env"]
    with pytest.raises(AssertionError, match=r"declares no \[env\] keys"):
        _env_key_offenders(config)


def test_an_empty_env_table_declares_no_env_keys() -> None:
    """An empty [env] used to raise a bare KeyError at the wall lookup."""
    config = _hardstand_config()
    config["env"] = {}
    with pytest.raises(AssertionError, match=r"declares no \[env\] keys"):
        _wall_offenders(config)


def test_a_config_without_the_wall_key_is_named() -> None:
    config = _hardstand_config()
    del _env(config)[WALL_KEY]
    with pytest.raises(AssertionError, match=f"does not declare {WALL_KEY}"):
        _wall_seconds(config)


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


def test_an_unquoted_wall_is_refused() -> None:
    config = _hardstand_config()
    _env(config)[WALL_KEY] = 420
    with pytest.raises(AssertionError, match="must be a quoted string"):
        _wall_seconds(config)


def _hardstand_config() -> dict[str, object]:
    with CONFIG_PATH.open("rb") as handle:
        return tomllib.load(handle)


def _where(needle: str) -> str:
    """``hardstand.toml:<line>`` for the first line starting with ``needle``."""
    for number, text in enumerate(CONFIG_PATH.read_text(encoding="utf-8").splitlines(), 1):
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


def _first_action(config: dict[str, object]) -> dict[str, object]:
    return _actions(config)[0]


def _seconds(raw: object, name: str, *, bare_unit: str | None = None) -> float:
    """A quoted duration as seconds; anything else is named, never a bare ValueError."""
    assert isinstance(raw, str), (
        f"hardstand.toml: {name} timeout must be a quoted string, not {type(raw).__name__}"
    )
    if bare_unit is not None and _NUMBER.match(raw):
        return float(raw) * _DURATION_SECONDS[bare_unit]
    match = _DURATION.match(raw)
    if match is None:
        raise AssertionError(f"hardstand.toml: {name} timeout {raw} is not a number of seconds")
    return float(match.group(1)) * _DURATION_SECONDS[match.group(2)]


def _timeout_seconds(action: dict[str, object]) -> float:
    return _seconds(action.get("timeout"), str(action["name"]))


def _wall_seconds(config: dict[str, object]) -> float:
    env = _env(config)
    assert WALL_KEY in env, (
        f"{_where(WALL_KEY)}: [env] does not declare {WALL_KEY}; every chain action's "
        "budget must clear the wall, so an absent wall cannot be checked"
    )
    return _seconds(env[WALL_KEY], WALL_KEY, bare_unit="s")


def _hook_blocks() -> list[dict[str, object]]:
    document = yaml.safe_load(HOOK_CONFIG_PATH.read_text(encoding="utf-8"))
    return [dict(hook) for repo in document["repos"] for hook in repo.get("hooks", ())]


def _engine_ids() -> frozenset[str]:
    """The hook ids the fan-out engine itself parses, from its own live code."""
    return frozenset(gate_fanout._gate_argv())


def _stages_by_hook() -> dict[str, frozenset[str]]:
    """Git hook types that run each hook the engine fans out.

    Read from the hook config and pinned against the engine's own parse, so a
    hook added to the fan-out cannot be missing a stage the roster walks.
    """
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
    missing = sorted(engine - set(stages))
    assert not missing, (
        f".pre-commit-config.yaml: the engine fans out {missing} but no stage is declared "
        "for them, so no action can be bound to their git hook type"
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
                    texts.append(script.read_text(encoding="utf-8", errors="replace"))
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
            found.update(_HOOK_TYPES["commit"])
        if _GIT_PUSH.search(text):
            found.update(_HOOK_TYPES["push"])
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
    wall = _wall_seconds(config)
    offenders: list[str] = []
    for name in sorted(_chain_actions(config)):
        budget = _timeout_seconds(_named(config, name))
        if not wall < budget:
            offenders.append(
                f"hardstand.toml: {name} budget {budget:g}s is not above the {wall:g}s fan-out wall"
            )
    return offenders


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
