"""Result error fields carry declared shapes, never raw exception text."""

from __future__ import annotations

import ast
import pathlib

from tests._error_door_trees import error_door_paths
from tests.chokepoint_paths import APP_ROOT, REST_ROOT, TRANSPORT_DIR
from tests.chokepoint_walks import (
    calls_named_leaf,
    dict_displays,
    offender_at,
    offender_list,
    resolved_expr_name,
    string_argument_node,
    tree_paths_under,
    try_blocks,
)
from tests.rules import Bites, Registry, Rule, Trips

_ERROR_DOOR_SURFACE_PATHS = error_door_paths()

# --------------------------------------------------------------------------- Error-envelope shape
ENVELOPE_SANCTIONED = frozenset({"exceptions.py", "error_rendering.py"})  # the serializer home


def _dict_keys(node: ast.Dict) -> set[str]:
    return {k.value for k in node.keys if isinstance(k, ast.Constant) and isinstance(k.value, str)}


def _envelope_dict_offenders(tree: ast.AST, path: pathlib.Path) -> list[str]:
    """Flag hand-rolled error envelopes; the factory is the only definition: any bare
    ``HTTPException(...)`` (laundered into a fabricated code), the pre-factory
    ``HTTPException(detail={...})`` literal, and any dict with all three keys.
    """
    offenders = [
        offender_at(
            path,
            call,
            "HTTPException detail= envelope literal"
            if any(
                kw.arg == "detail"
                and isinstance(kw.value, ast.Dict)
                and ({"code", "message"} <= _dict_keys(kw.value))
                for kw in call.keywords
            )
            else "bare HTTPException construction",
        )
        for call in calls_named_leaf(tree, {"HTTPException"})
    ]
    offenders.extend(
        offender_at(path, node, "error envelope dict literal")
        for node in dict_displays(tree)
        if {"code", "message", "details"} <= _dict_keys(node)
    )
    return offenders


_HAND_ROLLED_ERROR_ENVELOPES_FORBIDDEN = Rule(
    name="no-hand-rolled-error-envelopes",
    find=_envelope_dict_offenders,
    summary="Use the shared render_error/http_error, never a hand-built envelope",
    excludes=ENVELOPE_SANCTIONED,
    scope=error_door_paths,
    surface=_ERROR_DOOR_SURFACE_PATHS,
    bite=lambda: (
        # Four offenders from one source: two bare HTTPException builds, one detail= envelope literal, one
        # three-key dict.
        Trips(
            "raise HTTPException(status_code=404, detail={'code': 'not_found', 'message': 'gone'})\n"
            "response = {'code': 'pending', 'message': 'm', 'details': {}}\n"
            "raise HTTPException(status_code=404, detail='plain string')\n"
            "raise fastapi.HTTPException(status_code=500)\n",
            count=4,
        ),
    ),
    clean=lambda: (
        "from crawlutron_rest.api.exceptions import http_error\n"
        "raise http_error(404, 'not_found', 'gone')\n"
        "response = build_thing({'code': 1, 'message': 'x'})\n",
    ),
)


# Derived scan roots (never hand-listed): REST api, core orchestration, core transport.
_INV_B_ROOTS = (REST_ROOT / "api", APP_ROOT / "orchestration", TRANSPORT_DIR)


def _scope_paths(roots: tuple[pathlib.Path, ...], *, exclude: frozenset[str]) -> tuple[pathlib.Path, ...]:
    """Every module path under each root, minus the rule's exempt basenames; path-only, no parse."""
    skip = frozenset(exclude)
    return tuple(path for root in roots for path in tree_paths_under(root) if path.name not in skip)


_INV_B_SURFACE_PATHS = tuple(path for root in _INV_B_ROOTS for path in tree_paths_under(root))


# ----- INV-B: broad except must not map to a generic classification string
_BROAD_EXCEPT_CLASSIFICATION_SANCTIONED: frozenset[str] = frozenset()


def _is_broad_except(handler: ast.ExceptHandler) -> bool:
    exc = handler.type
    if exc is None:
        return True
    if isinstance(exc, ast.Name) and exc.id in {"Exception", "BaseException"}:
        return True
    return False


def _is_classification_ctor(tree: ast.AST, call: ast.Call) -> bool:
    """True if ``call``'s callee resolves to ``Classification`` — directly, via an
    import alias, or through an attribute chain ending in ``Classification``."""
    resolved = resolved_expr_name(tree, call.func)
    return bool(resolved) and resolved.rsplit(".", 1)[-1] == "Classification"


def _classification_literal_nodes(tree: ast.AST, node: ast.AST) -> list[ast.Constant]:
    """``classification=<str literal>`` keywords and ``Classification(<str literal>)`` ctors."""
    out: list[ast.Constant] = []
    if isinstance(node, ast.Call):
        for kw in node.keywords:
            if (
                kw.arg == "classification"
                and isinstance(kw.value, ast.Constant)
                and isinstance(kw.value.value, str)
            ):
                out.append(kw.value)
        if _is_classification_ctor(tree, node) and (constant := string_argument_node(node)) is not None:
            out.append(constant)
    return out


def _broad_except_classification_offenders(tree: ast.Module, path: pathlib.Path) -> list[str]:
    def hits():
        for tr in try_blocks(tree):
            for h in tr.handlers:
                if not _is_broad_except(h):
                    continue
                for node in ast.walk(h):
                    for lit in _classification_literal_nodes(tree, node):
                        yield (
                            lit,
                            (
                                f"broad except maps classification to string literal {lit.value!r}; "
                                "use a Classification member reference"
                            ),
                        )
                    if (
                        isinstance(node, ast.Assign)
                        and len(node.targets) == 1
                        and isinstance(node.targets[0], ast.Name)
                        and node.targets[0].id == "classification"
                        and isinstance(node.value, ast.Constant)
                        and isinstance(node.value.value, str)
                    ):
                        yield (
                            node.value,
                            (
                                f"broad except maps classification to string literal {node.value.value!r}; "
                                "use a Classification member reference"
                            ),
                        )

    return offender_list(path, hits())


NO_GENERIC_CLASSIFICATION_STRING_IN_BROAD_EXCEPT = Rule(
    name="no-generic-classification-string-in-broad-except",
    find=_broad_except_classification_offenders,
    summary="a broad except must use a Classification member, not a generic bucket string",
    excludes=_BROAD_EXCEPT_CLASSIFICATION_SANCTIONED,
    scope=lambda *, exclude: _scope_paths(_INV_B_ROOTS, exclude=exclude),
    surface=_INV_B_SURFACE_PATHS,
    bite=lambda: (
        Bites(
            "async def f():\n"
            "    try:\n"
            "        crawl()\n"
            "    except Exception:\n"
            '        return terminal_crawl_result(classification="network_error")\n',
            "broad except maps classification to string literal",
        ),
        Bites(
            "async def f():\n"
            "    try:\n"
            "        crawl()\n"
            "    except Exception:\n"
            '        return Classification("network_error")\n',
            "broad except maps classification to string literal",
        ),
        Bites(
            "async def f():\n"
            "    try:\n"
            "        crawl()\n"
            "    except Exception:\n"
            "        classification = 'network_error'\n",
            "broad except maps classification to string literal",
        ),
        # P1 (#806): import-alias callee evades a bare Name check.
        Bites(
            "from crawlutron.models.taxonomy import Classification as C\n"
            "async def f():\n"
            "    try:\n"
            "        crawl()\n"
            "    except Exception:\n"
            '        return terminal_crawl_result(classification=C("network_error"))\n',
            "broad except maps classification to string literal",
        ),
        # P1 (#806): attribute callee whose final component is Classification.
        Bites(
            "import crawlutron.models.taxonomy as m\n"
            "async def f():\n"
            "    try:\n"
            "        crawl()\n"
            "    except Exception:\n"
            '        return terminal_crawl_result(classification=m.Classification("network_error"))\n',
            "broad except maps classification to string literal",
        ),
    ),
    clean=lambda: (
        "async def f():\n"
        "    try:\n"
        "        crawl()\n"
        "    except Exception:\n"
        "        return terminal_crawl_result(classification=Classification.network_error)\n",
        "async def f():\n"
        "    try:\n"
        "        crawl()\n"
        "    except Exception:\n"
        '        return terminal_crawl_result(classification=Other("network_error"))\n',
    ),
)


# ----- INV-D: untrusted-I/O wait loops carry an overall wall-clock deadline
_INV_D_ROOTS = (REST_ROOT / "api", TRANSPORT_DIR, APP_ROOT / "extraction")
_INV_D_SURFACE_PATHS = tuple(path for root in _INV_D_ROOTS for path in tree_paths_under(root))
_IO_DEADLINE_SANCTIONED: frozenset[str] = frozenset()


def _awaited_calls(loop_node: ast.AST) -> list[tuple[ast.Await, ast.Call]]:
    """Every awaited call inside a loop, with the call narrowed."""
    found: list[tuple[ast.Await, ast.Call]] = []
    for n in ast.walk(loop_node):
        if isinstance(n, ast.Await) and isinstance(n.value, ast.Call):
            found.append((n, n.value))
    return found


def _io_await_names(loop_node: ast.AST) -> list[tuple[int, str]]:
    names: list[tuple[int, str]] = []
    for n, call in _awaited_calls(loop_node):
        fname: str | None = None
        if isinstance(call.func, ast.Attribute):
            fname = call.func.attr
        elif isinstance(call.func, ast.Name):
            fname = call.func.id
        if fname in {"wait_for", "read", "recv", "drain", "evaluate", "readuntil"}:
            names.append((n.lineno, fname))
    return names


def _uses_monotonic(node: ast.AST) -> bool:
    for n in ast.walk(node):
        if isinstance(n, ast.Call) and isinstance(n.func, ast.Attribute) and n.func.attr == "monotonic":
            return True
    return False


def _has_deadline_precheck(loop_node: ast.AST) -> bool:
    test = getattr(loop_node, "test", None)
    if test is not None and isinstance(test, ast.Compare) and _uses_monotonic(test):
        return True
    for stmt in getattr(loop_node, "body", []):
        if isinstance(stmt, ast.If) and _uses_monotonic(stmt.test):
            return True
    return False


def _has_computed_wait_for(loop_node: ast.AST) -> bool:
    def _is_computed(arg: ast.expr) -> bool:
        return isinstance(arg, ast.BinOp) and isinstance(arg.op, ast.Sub)

    for _, call in _awaited_calls(loop_node):
        if isinstance(call.func, ast.Name) and call.func.id == "wait_for":
            if any(_is_computed(kw.value) for kw in call.keywords if kw.arg == "timeout"):
                return True
            if any(_is_computed(a) for a in call.args):
                return True
    return False


def _deadline_loop_offenders(tree: ast.Module, path: pathlib.Path) -> list[str]:
    def hits():
        for node in ast.walk(tree):
            if not isinstance(node, (ast.While, ast.AsyncFor)):
                continue
            if not _io_await_names(node):
                continue
            if _has_deadline_precheck(node) or _has_computed_wait_for(node):
                continue
            yield node, "loop awaits I/O with no monotonic deadline or computed-remaining wait_for"

    return offender_list(path, hits())


NO_UNBOUND_IO_WAIT_LOOP = Rule(
    name="no-unbound-io-wait-loop",
    find=_deadline_loop_offenders,
    summary="a loop awaiting I/O must carry a monotonic deadline or computed-remaining wait_for",
    excludes=_IO_DEADLINE_SANCTIONED,
    scope=lambda *, exclude: _scope_paths(_INV_D_ROOTS, exclude=exclude),
    surface=_INV_D_SURFACE_PATHS,
    bite=lambda: (
        Bites(
            "import time\nasync def f():\n    while True:\n        await asyncio.wait_for(op(), 30)\n",
            "loop awaits I/O with no monotonic deadline or computed-remaining wait_for",
        ),
        # P1 (#807): async for over an untrusted I/O stream with no deadline.
        Bites(
            "import asyncio\n"
            "async def f(stream):\n"
            "    async for chunk in stream:\n"
            "        await asyncio.wait_for(chunk, 30)\n",
            "loop awaits I/O with no monotonic deadline or computed-remaining wait_for",
        ),
    ),
    clean=lambda: (
        "import time\n"
        "async def f():\n"
        "    deadline = time.monotonic() + 30\n"
        "    while True:\n"
        "        if time.monotonic() >= deadline:\n"
        "            return\n"
        "        await asyncio.wait_for(op(), deadline - time.monotonic())\n",
        "import asyncio\n"
        "async def f(stream):\n"
        "    deadline = time.monotonic() + 30\n"
        "    async for chunk in stream:\n"
        "        if time.monotonic() >= deadline:\n"
        "            return\n"
        "        await asyncio.wait_for(chunk, deadline - time.monotonic())\n",
    ),
)


RULES = Registry(
    (
        _HAND_ROLLED_ERROR_ENVELOPES_FORBIDDEN,
        NO_GENERIC_CLASSIFICATION_STRING_IN_BROAD_EXCEPT,
        NO_UNBOUND_IO_WAIT_LOOP,
    )
)
test_rules_clean, test_rules_bite = RULES.as_tests()


# Known failures classify to named rows, never the network_error fallback
def test_known_storage_refusals_classify_not_network_error() -> None:
    """ReadRejected and WriteRejected are knowable storage failures; they must not
    degrade to the generic network_error fallback."""
    from crawlutron.models.taxonomy import Classification
    from crawlutron.storage.safe_db import ReadRejected, WriteRejected
    from crawlutron.transport.classification import classify_error_code

    for exc in (ReadRejected("boom"), WriteRejected("boom")):
        classified = classify_error_code(exc)
        assert classified == Classification.connection_error
        assert classified != Classification.network_error
    # A genuinely unknowable exception still falls back to network_error.
    assert classify_error_code(RuntimeError("boom")) == Classification.network_error
