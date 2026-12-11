"""Blocking calls never run on the event loop: one class rule, its catalogue and its ratchet.

The catalogue is knowledge (which callees block); the walk is structural. Dynamic holes
are stated in the rule summary: getattr callables, C bindings, untyped receivers, deep helpers.
"""

from __future__ import annotations

import ast
import functools
import importlib
import inspect
import pathlib
import sqlite3
from collections import Counter
from dataclasses import dataclass

from crawlutron.transport import body_decode, decompression, extraction_offload, pinned_dns
from tests.chokepoint_paths import TESTS_DIR, relative_posix
from tests.chokepoint_walks import (
    app_trees,
    async_function_defs,
    functions,
    local_nodes,
    nodes_of,
    offender_at,
    resolved_call_name,
    resolved_expr_name,
)
from tests.rules import Bites, Registry, Rule, Silent, Trips

#: A test module is never on the production loop: the same blocking shape that reds
#: under app/ is quiet here, and the path is what decides it.
_TEST_ONLY_PREFIX = "tests/"


@dataclass(frozen=True)
class BlockingCall:
    """One blocking callee: its ratchet family and its import-resolved spelling."""

    family: str
    module: str
    name: str

    @property
    def spelled(self) -> str:
        return f"{self.module}.{self.name}"

    def matches(self, resolved: str) -> bool:
        """Whether a call resolving to ``resolved`` is this callee.

        A builtin resolves bare (``open``), everything else through its module.
        """
        if self.module == "builtins":
            return resolved == self.name
        return resolved == self.spelled


def _family(family: str, module: str, names: tuple[str, ...]) -> tuple[BlockingCall, ...]:
    return tuple(BlockingCall(family, module, name) for name in names)


#: The blocking catalogue. Every entry is verified against its real module at pin
#: time by ``_catalogue_resolves``, so a rename reds instead of silently un-sanctioning.
BLOCKING_CALLS: tuple[BlockingCall, ...] = (
    BlockingCall("sleep", "time", "sleep"),
    *_family("subprocess", "subprocess", ("run", "call", "check_output", "check_call", "Popen")),
    BlockingCall("sqlite", "sqlite3", "connect"),
    *_family("socket", "socket", ("socket", "create_connection", "getaddrinfo")),
    BlockingCall("file-io", "builtins", "open"),
    *_family(
        "file-io",
        "pathlib",
        ("Path.read_text", "Path.read_bytes", "Path.write_text", "Path.write_bytes"),
    ),
    *_family(
        "sync-http",
        "requests",
        ("get", "post", "put", "patch", "delete", "head", "options", "request"),
    ),
    *_family(
        "sync-http",
        "httpx",
        ("get", "post", "put", "patch", "delete", "head", "options", "request", "stream"),
    ),
    *_family("hashing", "hashlib", ("pbkdf2_hmac", "scrypt")),
    BlockingCall("decompression", "zlib", "decompress"),
    BlockingCall("decompression", "gzip", "decompress"),
    BlockingCall("decompression", "brotli", "decompress"),
    *_family("json", "json", ("loads", "dumps")),
    BlockingCall("cpu-door", "crawlutron.transport.decompression", "decompress_body"),
    BlockingCall("cpu-door", "crawlutron.transport.body_decode", "decode_body"),
    BlockingCall("cpu-door", "crawlutron_extract", "extract"),
)

#: The modules whose ``__all__`` owns the awaited off-loop vocabulary. The tuple is
#: the ownership declaration; every NAME comes from ``__all__``, never from here.
_DOOR_MODULES = (body_decode, decompression, extraction_offload, pinned_dns)

#: Scheduling doors that hand work to a worker by construction, so a call to one is
#: never itself the blocking site; the work they are handed is.
_ASYNCIO_DOORS = frozenset({"asyncio.sleep", "asyncio.to_thread"})


def _catalogue_resolves() -> None:
    """Every catalogue entry exists on its real module; a rename reds here."""
    for entry in BLOCKING_CALLS:
        module = importlib.import_module(entry.module)
        target: object = module
        for part in entry.name.split("."):
            target = getattr(target, part)
        assert callable(target), f"{entry.spelled} is not callable"


def _doors_are_declared() -> None:
    """Each door module declares at least one awaited off-loop door in ``__all__``."""
    for module in _DOOR_MODULES:
        found = _doors_of(module)
        assert found, (
            f"{module.__name__} declares no awaited off-loop door; the vocabulary this "
            "rule sanctions is derived from it, so a renamed door must red here, not vanish"
        )


@functools.cache
def _doors_of(module: object) -> frozenset[str]:
    """The awaited doors one module declares: its ``__all__`` when declared, else its
    public coroutine members."""
    declared = getattr(module, "__all__", None)
    names = declared if declared is not None else dir(module)
    return frozenset(
        name
        for name in names
        if not name.startswith("_") and inspect.iscoroutinefunction(getattr(module, name, None))
    )


@functools.cache
def _awaited_doors() -> frozenset[str]:
    """The off-loop vocabulary, derived from the door modules' own ``__all__``."""
    return frozenset(name for module in _DOOR_MODULES for name in _doors_of(module))


@functools.cache
def _atwin_twins(tree: ast.Module) -> frozenset[str]:
    """Every async twin the tree declares as ``a_name = atwin(sync_name)``."""
    twins: set[str] = set()
    for node in nodes_of(tree):
        if not isinstance(node, ast.Assign) or not isinstance(node.value, ast.Call):
            continue
        callee = node.value.func
        spelled = callee.id if isinstance(callee, ast.Name) else getattr(callee, "attr", "")
        if spelled != "atwin":
            continue
        twins.update(target.id for target in node.targets if isinstance(target, ast.Name))
    return frozenset(twins)


@functools.cache
def _sqlite_methods() -> dict[str, frozenset[str]]:
    """The public methods of the sqlite connection types, derived from sqlite3."""
    derived: dict[str, frozenset[str]] = {}
    for name in ("Connection", "Cursor"):
        owner = getattr(sqlite3, name)
        derived[name] = frozenset(
            member
            for member in dir(owner)
            if not member.startswith("_") and callable(getattr(owner, member, None))
        )
    return derived


#: Names that hold a sqlite handle by convention, where no annotation says so.
_SQLITE_CONVENTIONAL = {
    "conn": "sqlite3.Connection",
    "connection": "sqlite3.Connection",
    "cursor": "sqlite3.Cursor",
}


def _sqlite_receivers(function: ast.AST, tree: ast.Module) -> dict[str, str]:
    """Local name -> sqlite type, from annotations, ``connect`` assignments and convention."""
    receivers: dict[str, str] = {}
    for node in nodes_of(function):
        if isinstance(node, ast.arg) and node.annotation is not None:
            spelled = resolved_expr_name(tree, node.annotation)
            if spelled in {"sqlite3.Connection", "sqlite3.Cursor"}:
                receivers[node.arg] = spelled
        elif isinstance(node, ast.Assign) and isinstance(node.value, ast.Call):
            if resolved_call_name(tree, node.value) != "sqlite3.connect":
                continue
            for target in node.targets:
                if isinstance(target, ast.Name):
                    receivers[target.id] = "sqlite3.Connection"
    for name, owner in _SQLITE_CONVENTIONAL.items():
        receivers.setdefault(name, owner)
    return receivers


def _local_calls(root: ast.AST) -> tuple[ast.Call, ...]:
    """Calls in ``root``'s own body, never inside a nested def or class."""
    return tuple(node for node in local_nodes(root) if isinstance(node, ast.Call))


def _is_offload(call: ast.Call, tree: ast.Module) -> bool:
    """Whether a call is an off-loop door: an asyncio scheduling call, a derived door
    name, or an atwin twin."""
    resolved = resolved_call_name(tree, call)
    leaf = resolved.rsplit(".", 1)[-1]
    if resolved in _ASYNCIO_DOORS or resolved.endswith(".run_in_executor"):
        return True
    return leaf in _awaited_doors() or leaf in _atwin_twins(tree)


@functools.cache
def _offloaded_nodes(tree: ast.Module) -> frozenset[int]:
    """Ids of nodes inside a lambda handed to an off-loop door.

    ``to_thread(lambda: blocking())`` runs that lambda on a worker, so its body is
    not an on-loop site and the boundary must swallow the whole subtree.
    """
    offloaded: set[int] = set()
    for node in nodes_of(tree):
        if not (isinstance(node, ast.Call) and _is_offload(node, tree)):
            continue
        for argument in (*node.args, *(keyword.value for keyword in node.keywords)):
            if isinstance(argument, ast.Lambda):
                offloaded.update(id(inner) for inner in ast.walk(argument))
    return frozenset(offloaded)


def _blocking_family(call: ast.Call, tree: ast.Module, receivers: dict[str, str]) -> str | None:
    """The ratchet family a call belongs to, or None when it is not in the catalogue."""
    resolved = resolved_call_name(tree, call)
    for entry in BLOCKING_CALLS:
        if entry.matches(resolved):
            return entry.family
    if isinstance(call.func, ast.Attribute):
        owner = receivers.get(ast.unparse(call.func.value))
        if owner is not None and call.func.attr in _sqlite_methods()[owner.rsplit(".", 1)[-1]]:
            return "sqlite"
    return None


def _sites_in(function: ast.AST, tree: ast.Module, path: pathlib.Path) -> list[tuple[str, str]]:
    """Blocking calls in one function's own body, with the off-loop half applied."""
    offloaded = _offloaded_nodes(tree)
    receivers = _sqlite_receivers(function, tree)
    sites: list[tuple[str, str]] = []
    for call in _local_calls(function):
        if id(call) in offloaded or _is_offload(call, tree):
            continue
        family = _blocking_family(call, tree, receivers)
        if family is None:
            continue
        sites.append(
            (
                family,
                offender_at(
                    path,
                    call,
                    f"{ast.unparse(call.func)} blocks the event loop without an off-loop door",
                ),
            )
        )
    return sites


def _helper_sites(
    function: ast.AsyncFunctionDef, tree: ast.Module, path: pathlib.Path
) -> list[tuple[str, str]]:
    """Blocking calls one hop of same-module sync helper reaches from ``function``."""
    helpers = {node.name: node for node in functions(tree) if isinstance(node, ast.FunctionDef)}
    sites: list[tuple[str, str]] = []
    for call in _local_calls(function):
        if not isinstance(call.func, ast.Name) or _is_offload(call, tree):
            continue
        helper = helpers.get(call.func.id)
        if helper is None or helper is function:
            continue
        for family, site in _sites_in(helper, tree, path):
            sites.append((family, site.replace(" blocks", f" blocks (via {call.func.id}())", 1)))
    return sites


@functools.cache
def _blocking_sites(tree: ast.Module, path: pathlib.Path) -> tuple[tuple[str, str], ...]:
    """Every blocking call on the loop in one module, as ``(family, offender)``."""
    if relative_posix(path).startswith(_TEST_ONLY_PREFIX):
        return ()
    sites: list[tuple[str, str]] = []
    for function in async_function_defs(tree):
        sites.extend(_sites_in(function, tree, path))
        sites.extend(_helper_sites(function, tree, path))
    return tuple(sites)


def _blocking_offenders(tree: ast.Module, path: pathlib.Path) -> list[str]:
    """The rule's detector: every blocking call an async frame reaches on the loop."""
    return [offender for _family, offender in _blocking_sites(tree, path)]


def _premise() -> None:
    """The catalogue and the door vocabulary are each derived from a live source."""
    _catalogue_resolves()
    _doors_are_declared()


_ONE_HOP = "def _wait():\n    time.sleep(1)\nasync def handler():\n    _wait()\n"

BLOCKING_CALLS_STAY_OFF_THE_LOOP = Rule(
    name="blocking-calls-stay-off-the-loop",
    find=_blocking_offenders,
    summary=(
        "A blocking call on the event loop stalls every in-flight request. One hop of "
        "same-module sync helper indirection is followed; getattr-computed callables, "
        "third-party C bindings, untyped receivers and deeper helpers are not claimed."
    ),
    premise=_premise,
    bite=lambda: (
        Bites("async def f():\n    time.sleep(1)\n", "time.sleep"),
        Bites("async def f(p):\n    open(p).read()\n", "open"),
        Bites(
            "import sqlite3\nasync def f(c: sqlite3.Connection):\n    c.execute('select 1')\n",
            "c.execute",
        ),
        Bites("async def f():\n    requests.get('http://x')\n", "requests.get"),
        Bites("async def f(b):\n    zlib.decompress(b)\n", "zlib.decompress"),
        Bites(_ONE_HOP, "via _wait()"),
        Trips(
            "async def f():\n    time.sleep(1)\n    json.loads('{}')\n",
            count=2,
        ),
    ),
    clean=lambda: (
        "async def f(g):\n    return await asyncio.to_thread(g)\n",
        "async def f():\n    await asyncio.sleep(1)\n",
        "from crawlutron.transport.body_decode import decode_body_off_loop\n"
        "async def f(b):\n    return await decode_body_off_loop(b, None)\n",
        # A sync frame with no async ancestor: startup recovery and test setup are entitled.
        "def f():\n    time.sleep(1)\n",
        # The blocking body runs in the worker the door hands it to, not on the loop.
        "async def f(g):\n    return await asyncio.to_thread(lambda: time.sleep(1))\n",
        # A twin declared from the sync call is the off-loop spelling of it.
        "class S:\n    aload = atwin(load)\nasync def f(s):\n    return await s.aload(1)\n",
        Silent(
            "async def f():\n    time.sleep(1)\n",
            at=TESTS_DIR / "test_probe.py",
        ),
    ),
)

RULES = Registry((BLOCKING_CALLS_STAY_OFF_THE_LOOP,))

#: Down-only budget per family. A family at zero has no row: the subset assertion
#: below is then an unconditional zero for it, so a sealed group cannot reopen.
_BUDGETS: dict[str, int] = {}


@functools.cache
def _live_counts() -> Counter[str]:
    """Today's offenders per family over the whole app tree."""
    return Counter(family for path, tree in app_trees() for family, _offender in _blocking_sites(tree, path))


def test_every_rule_has_a_working_bite() -> None:
    """The rule's proofs run; the live tree is governed by the budgeted census below."""
    RULES.check_all_bite()


def test_blocking_calls_stay_off_the_loop() -> None:
    trees = app_trees()
    assert len(trees) > 100, f"the sweep reached only {len(trees)} modules; an empty walk proves nothing"
    counts = _live_counts()
    over = {
        family: (count, _BUDGETS.get(family, 0))
        for family, count in counts.items()
        if count > _BUDGETS.get(family, 0)
    }
    assert not over, f"blocking work grew on the event loop (family: count/budget): {over}"


def test_every_budget_is_tight() -> None:
    counts = _live_counts()
    stale = {
        family: (budget, counts.get(family, 0))
        for family, budget in _BUDGETS.items()
        if counts.get(family, 0) != budget
    }
    assert not stale, (
        f"budget no longer matches the tree (budget/measured): {stale}. Lower it in the same "
        "commit that earned it; a row at zero is deleted, never left standing"
    )
