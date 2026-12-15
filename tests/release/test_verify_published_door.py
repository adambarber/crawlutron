"""One-door shape rows for the published-roster verifier's subprocess use (#2301)."""

from __future__ import annotations

import ast
import inspect
from collections.abc import Callable

import pytest

from scripts.release import verify_published as module

#: The subprocess members that can spawn a process; CompletedProcess and PIPE spawn nothing.
_SUBPROCESS_SPAWN = frozenset(
    {"run", "call", "check_call", "check_output", "Popen", "getoutput", "getstatusoutput"}
)
#: The spawn family of the other two modules, which also expose helpers that spawn nothing.
_OS_SPAWN = frozenset(
    {
        "system",
        "popen",
        "spawnv",
        "spawnl",
        "spawnvp",
        "spawnlp",
        "spawnve",
        "spawnle",
        "spawnlpe",
        "spawnvpe",
        "execv",
        "execvp",
        "execve",
        "execl",
        "execle",
        "execlp",
        "execlpe",
        "execvpe",
        "posix_spawn",
        "posix_spawnp",
        "fork",
        "forkpty",
    }
)
_ASYNCIO_SPAWN = frozenset({"create_subprocess_exec", "create_subprocess_shell"})
_SPAWN = {"subprocess": _SUBPROCESS_SPAWN, "os": _OS_SPAWN, "asyncio": _ASYNCIO_SPAWN}


def _module_name(node: ast.expr, aliases: dict[str, str]) -> str | None:
    """The spawn-capable module an expression names, following local module aliases."""
    if not isinstance(node, ast.Name):
        return None
    name = aliases.get(node.id, node.id)
    return name if name in _SPAWN else None


def _attribute_member(node: ast.Attribute, aliases: dict[str, str]) -> str | None:
    """The spawn member one attribute names, following a module alias."""
    module = _module_name(node.value, aliases)
    if module is not None and node.attr in _SPAWN[module]:
        return f"{module}.{node.attr}"
    return None


def _getattr_member(node: ast.Call, aliases: dict[str, str]) -> str | None:
    """The spawn member ``getattr(module, "member")`` names, never a data member."""
    if not (isinstance(node.func, ast.Name) and node.func.id == "getattr" and len(node.args) >= 2):
        return None
    module = _module_name(node.args[0], aliases)
    literal = node.args[1]
    if module is None or not isinstance(literal, ast.Constant) or not isinstance(literal.value, str):
        return None
    return f"{module}.{literal.value}" if literal.value in _SPAWN[module] else None


def _command_member(node: ast.expr, aliases: dict[str, str]) -> str | None:
    """The spawn member a callee expression names directly, if it names one."""
    if isinstance(node, ast.Attribute):
        return _attribute_member(node, aliases)
    if isinstance(node, ast.Call):
        return _getattr_member(node, aliases)
    return None


def _assigned(node: ast.AST) -> tuple[list[ast.expr], ast.expr | None]:
    """The targets and value an assignment statement carries, or nothing for any other node."""
    if isinstance(node, ast.Assign):
        return list(node.targets), node.value
    if isinstance(node, ast.AnnAssign):
        return [node.target], node.value
    return [], None


def _single_assignment(node: ast.AST) -> tuple[str, ast.expr] | None:
    """The lone simple-name target and value of an assignment, if it has exactly one."""
    targets, value = _assigned(node)
    if value is None or len(targets) != 1 or not isinstance(targets[0], ast.Name):
        return None
    return targets[0].id, value


def _close_bindings(
    statements: list[ast.AST],
    bindings: dict[str, str],
    resolve: Callable[[ast.expr], str | None],
) -> dict[str, str]:
    """Extend a binding map until a pass adds nothing, following aliases across hops."""
    changed = True
    while changed:
        changed = False
        for statement in statements:
            assigned = _single_assignment(statement)
            if assigned is None:
                continue
            target, value = assigned
            resolved = resolve(value)
            if resolved and bindings.get(target) != resolved:
                bindings[target] = resolved
                changed = True
    return bindings


def _module_aliases(tree: ast.Module) -> dict[str, str]:
    """Local names bound to a spawn-capable module, following aliases across hops."""
    aliases: dict[str, str] = {}
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for alias in node.names:
                if alias.name in _SPAWN and alias.asname:
                    aliases[alias.asname] = alias.name
    return _close_bindings(list(ast.walk(tree)), aliases, lambda value: _module_name(value, aliases))


def _bound_members(tree: ast.Module, aliases: dict[str, str]) -> dict[str, str]:
    """Local names bound to one spawn member through imports, bindings, star imports and aliases."""
    found: dict[str, str] = {}
    for node in (item for item in ast.walk(tree) if isinstance(item, ast.ImportFrom)):
        module = node.module
        if module not in _SPAWN:
            continue
        for alias in node.names:
            if alias.name == "*":
                for star_member in _SPAWN[module]:
                    found[star_member] = f"{module}.{star_member}"
            elif alias.name in _SPAWN[module]:
                found[alias.asname or alias.name] = f"{module}.{alias.name}"

    def resolve(value: ast.expr) -> str | None:
        member = _command_member(value, aliases)
        if member is None and isinstance(value, ast.Name):
            member = "_run" if value.id == "_run" else found.get(value.id)
        return member

    return _close_bindings(list(ast.walk(tree)), found, resolve)


def _named_member(func: ast.expr, bound: dict[str, str]) -> str | None:
    """The command a callee names through a bare name: the shared runner, or a binding of one."""
    if not isinstance(func, ast.Name):
        return None
    return "_run" if func.id == "_run" else bound.get(func.id)


def _command_calls(source: str) -> list[str]:
    """Every spawn call outside ``_execute``, resolved by callable through imports and aliases.

    A bare ``os.system``, an ``asyncio`` subprocess creator, a pulled-out module or member and a
    ``getattr`` spelling are named; a data member or a same-sounding local function stays quiet.
    """
    tree = ast.parse(source)
    doors = [
        node
        for node in tree.body
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)) and node.name == "_execute"
    ]
    inside = {id(inner) for door in doors for inner in ast.walk(door)}
    aliases = _module_aliases(tree)
    bound = _bound_members(tree, aliases)

    found: list[str] = []
    for node in ast.walk(tree):
        if isinstance(node, ast.Call) and id(node) not in inside:
            member = _command_member(node.func, aliases) or _named_member(node.func, bound)
            if member:
                found.append(member)
    return found


def test_the_only_way_a_command_runs_is_inside_the_one_execute_door() -> None:
    """A second door is invisible to the read-only row: assert the shape of the whole module."""
    source = inspect.getsource(module)
    calls = _command_calls(source)

    assert "def _execute(" in source, "the module declares no _execute door, so this gate guards nothing"
    assert calls == [], f"{module.__file__} runs commands outside _execute: {calls}"


@pytest.mark.parametrize(
    ("body", "named"),
    [
        ("return subprocess.run(command)", "subprocess.run"),
        ("return _run(command)", "_run"),
        ("return os.system(command)", "os.system"),
        ("return asyncio.create_subprocess_exec(command)", "asyncio.create_subprocess_exec"),
        ("runner = subprocess.run\n    return runner(command)", "subprocess.run"),
        ("from subprocess import run\n    return run(command)", "subprocess.run"),
        ("sp = subprocess\n    return sp.run(command)", "subprocess.run"),
        ('return getattr(subprocess, "run")(command)', "subprocess.run"),
        ("import subprocess as sp\n    return sp.run(command)", "subprocess.run"),
        ("return os.execl(command, command)", "os.execl"),
        ("return os.execle(command, command, {})", "os.execle"),
        ("return os.execlp(command, command)", "os.execlp"),
        ("return os.execlpe(command, command, {})", "os.execlpe"),
        ("return os.execvpe(command, [], {})", "os.execvpe"),
        ("return os.spawnve(0, command, [], {})", "os.spawnve"),
        ("return os.spawnle(0, command, [], {})", "os.spawnle"),
        ("return os.spawnvpe(0, command, [], {})", "os.spawnvpe"),
        ("return os.spawnlpe(0, command, [], {})", "os.spawnlpe"),
        ("return os.posix_spawnp(command, [], {})", "os.posix_spawnp"),
        ("return os.fork()", "os.fork"),
        ("return os.forkpty()", "os.forkpty"),
        ("from os import execl\n    return execl(command, command)", "os.execl"),
        ("from subprocess import *\n    return run(command)", "subprocess.run"),
        (
            "runner = subprocess.run\n    r2 = runner\n    return r2(command)",
            "subprocess.run",
        ),
        (
            "from subprocess import run\n    r1 = run\n    r2 = r1\n    return r2(command)",
            "subprocess.run",
        ),
        (
            "def outer():\n        def _execute(command):\n"
            "            return subprocess.run(command)\n"
            "        return _execute(command)",
            "subprocess.run",
        ),
        (
            "class Second:\n        def _execute(self, command):\n"
            "            return subprocess.run(command)\n    return Second",
            "subprocess.run",
        ),
    ],
    ids=[
        "raw-subprocess",
        "shared-runner",
        "os-system",
        "asyncio-subprocess",
        "bound-member",
        "from-import",
        "module-alias",
        "getattr-member",
        "import-alias",
        "os-execl",
        "os-execle",
        "os-execlp",
        "os-execlpe",
        "os-execvpe",
        "os-spawnve",
        "os-spawnle",
        "os-spawnvpe",
        "os-spawnlpe",
        "os-posix-spawnp",
        "os-fork",
        "os-forkpty",
        "from-os-import-execl",
        "star-import-run",
        "multi-hop-runner",
        "multi-hop-bound",
        "nested-execute",
        "class-method-execute",
    ],
)
def test_the_one_door_row_bites_a_second_door(body: str, named: str) -> None:
    """A planted second door must be named, or the row above is green for the wrong reason."""
    planted = f'"""planted."""\n\n\ndef leak(command):\n    {body}\n'

    assert _command_calls(planted) == [named]


def test_the_one_door_row_stays_quiet_about_a_local_helper() -> None:
    """A local function whose name sounds like a door is not one: the check resolves, never matches."""
    planted = (
        "def _run_all(command):\n    return command\n\n\ndef leak(command):\n    return _run_all(command)\n"
    )
    assert _command_calls(planted) == []


def test_the_one_door_row_stays_quiet_about_subprocess_data_members() -> None:
    """CompletedProcess, PIPE and list2cmdline spawn nothing; only a spawn member is a door."""
    planted = (
        "def leak(command):\n"
        "    done = subprocess.CompletedProcess(command, 0, subprocess.PIPE)\n"
        "    text = subprocess.list2cmdline(command)\n"
        '    return getattr(subprocess, "PIPE"), done, text\n'
    )
    assert _command_calls(planted) == []


@pytest.mark.parametrize("member", sorted(_OS_SPAWN))
def test_the_one_door_row_bites_every_os_spawn_member(member: str) -> None:
    """Every declared os spawn spelling is detected through the os module."""
    planted = f'"""planted."""\n\n\ndef leak(command):\n    return os.{member}(command)\n'
    assert _command_calls(planted) == [f"os.{member}"]


@pytest.mark.parametrize("module", sorted(_SPAWN))
def test_the_one_door_row_bites_a_star_import(module: str) -> None:
    """A star import of a spawn-capable module binds every declared spawn member bare."""
    member = sorted(_SPAWN[module])[0]
    planted = (
        f'"""planted."""\n\n\ndef leak(command):\n    from {module} import *\n    return {member}(command)\n'
    )
    assert _command_calls(planted) == [f"{module}.{member}"]


def test_the_one_door_row_exempts_only_the_module_level_execute_door() -> None:
    """A module-level _execute is the sanctioned door; nested or method spellings are not exempt."""
    planted = "def _execute(command):\n    return subprocess.run(command)\n"
    assert _command_calls(planted) == []
