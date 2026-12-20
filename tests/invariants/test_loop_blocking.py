"""Blocking calls never run on the event loop: one class rule, its catalogue and its ratchet.

The catalogue is knowledge (which callees block); the walk is structural. Dynamic holes
are stated in the rule summary: getattr callables, C bindings, untyped receivers, deep helpers.
"""

from __future__ import annotations

import ast
import functools
import importlib
import pathlib
import sqlite3
from dataclasses import dataclass

from tests.chokepoint_paths import APP_ROOT, TESTS_DIR, TRANSPORT_DIR, relative_posix
from tests.chokepoint_walks import (
    app_trees,
    async_function_defs,
    functions,
    local_nodes,
    module_name,
    nodes_of,
    offender_at,
    read_file_text,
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


@functools.cache
def _atwin_twins(tree: ast.Module) -> frozenset[str]:
    """Every async twin the tree declares as ``a_name = atwin(sync_name)``."""
    twins: set[str] = set()
    for node in (node for node in nodes_of(tree) if isinstance(node, ast.Assign)):
        if not isinstance(node.value, ast.Call):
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
    arg_nodes = [n for n in nodes_of(function) if isinstance(n, ast.arg) and n.annotation is not None]
    for arg_node in arg_nodes:
        annotation = arg_node.annotation
        assert annotation is not None
        spelled = resolved_expr_name(tree, annotation)
        if spelled in {"sqlite3.Connection", "sqlite3.Cursor"}:
            receivers[arg_node.arg] = spelled
    for node in nodes_of(function):
        if not (isinstance(node, ast.Assign) and isinstance(node.value, ast.Call)):
            continue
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
    """Whether a call is an off-loop door: an asyncio scheduling call or an atwin twin."""
    resolved = resolved_call_name(tree, call)
    if resolved in _ASYNCIO_DOORS or resolved.endswith(".run_in_executor"):
        return True
    return resolved.rsplit(".", 1)[-1] in _atwin_twins(tree)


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


def _blocking_family(call: ast.Call, tree: ast.Module, receivers: dict[str, str], module: str) -> str | None:
    """The ratchet family a call belongs to, or None when it is not in the catalogue."""
    resolved = resolved_call_name(tree, call, module=module)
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
    module = module_name(path)
    sites: list[tuple[str, str]] = []
    for call in _local_calls(function):
        if id(call) in offloaded or _is_offload(call, tree):
            continue
        family = _blocking_family(call, tree, receivers, module)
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
    """The catalogue is derived from a live source."""
    _catalogue_resolves()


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
        # A door call is not blocking work: the catalogue names blocking callees only.
        "from crawlutron.transport.body_decode import decode_body_off_loop\n"
        "async def f(b):\n    return await decode_body_off_loop(b, None)\n",
        # A sync frame with no async ancestor: startup recovery and test setup are entitled.
        "def f():\n    time.sleep(1)\n",
        # The blocking body runs in the worker the door hands it to, not on the loop.
        "async def f(g):\n    return await asyncio.to_thread(lambda: time.sleep(1))\n",
        # The import binding wins the resolution, so ONLY the twin clause spares this:
        # delete it and time.sleep is catalogued again.
        "from time import sleep\nsleep = atwin(sleep)\nasync def f():\n    await sleep(1)\n",
        Silent(
            "async def f():\n    time.sleep(1)\n",
            at=TESTS_DIR / "test_probe.py",
        ),
    ),
)

RULES = Registry((BLOCKING_CALLS_STAY_OFF_THE_LOOP,))
test_rules_clean, test_rules_bite = RULES.as_tests()


@functools.cache
def _blocking_sites_of_tree(path: pathlib.Path, tree: ast.Module) -> tuple[str, ...]:
    """One module's offenders, the family dropped: the message names file and line."""
    return tuple(offender for _family, offender in _blocking_sites(tree, path))


def test_a_same_module_call_to_a_catalogued_name_is_caught() -> None:
    """Mutant: the module-definition seed deleted -- the call resolves bare and vanishes."""
    path = TRANSPORT_DIR / "decompression.py"
    source = read_file_text(path) + (
        "\nasync def probe(b):\n    return decompress_body(b, 'gzip', max_output_bytes=8)\n"
    )
    offenders = BLOCKING_CALLS_STAY_OFF_THE_LOOP.offenders(ast.parse(source), path)
    assert offenders, "a same-module call to a catalogued CPU door was invisible"


def test_the_same_module_seed_is_path_exact_not_leaf_matching() -> None:
    """A local ``decompress_body`` in another module is not the catalogue entry."""
    source = (
        "def decompress_body(body, coding, *, max_output_bytes):\n"
        "    return body\n"
        "async def probe(b):\n"
        "    return decompress_body(b, 'gzip', max_output_bytes=8)\n"
    )
    assert (
        BLOCKING_CALLS_STAY_OFF_THE_LOOP.offenders(ast.parse(source), APP_ROOT / "transport" / "unrelated.py")
        == []
    )


def test_blocking_calls_stay_off_the_loop() -> None:
    trees = app_trees()
    assert len(trees) > 100, f"the sweep reached only {len(trees)} modules; an empty walk proves nothing"
    offenders = [offender for path, tree in trees for offender in _blocking_sites_of_tree(path, tree)]
    assert not offenders, "blocking work grew on the event loop:\n" + "\n".join(offenders)
