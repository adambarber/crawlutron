"""Result error fields carry declared shapes, never raw exception text."""

from __future__ import annotations

import ast
import pathlib

from tests._error_door_trees import error_door_trees
from tests.chokepoint_paths import APP_ROOT, REST_ROOT, TRANSPORT_DIR
from tests.chokepoint_walks import (
    calls_named_leaf,
    dict_displays,
    named_calls_to_any,
    offender_at,
    resolved_expr_name,
    trees_excluding,
    try_blocks,
)
from tests.rules import Bites, Registry, Rule, Trips

_ERROR_DOOR_SURFACE_PATHS = tuple(path for path, _ in error_door_trees())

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
    scope=error_door_trees,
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


# --------------------------------------------------------------------------- Raw exception text never

# owners: build/classify the terminal sinks themselves


_RESULT_ERROR_SINKS = frozenset({"CrawlResult", "terminal_crawl_result"})
_TOOL_ERROR_SINKS = frozenset({"ToolResult"})


_EXCEPTION_NAMES = frozenset({"error", "exc", "exception", "err"})
_SANCTIONED_TOOL_TEXT_ARG = "rendered.message"  # resolved renderer message; never a name allowlist


def _is_raw_exception_text(value: ast.expr, tree: ast.AST, *, named_arg: bool = False) -> bool:
    """Flag raw exception text; ToolResult.text admits only the renderer's str(rendered.message)."""
    if isinstance(value, ast.Call) and isinstance(value.func, ast.Name) and value.func.id in ("str", "repr"):
        if not named_arg:
            return True
        if not value.args:
            return True
        return resolved_expr_name(tree, value.args[0]) != _SANCTIONED_TOOL_TEXT_ARG
    if isinstance(value, ast.JoinedStr):
        return any(
            isinstance(part, ast.FormattedValue)
            and isinstance(part.value, ast.Name)
            and part.value.id in _EXCEPTION_NAMES
            for part in value.values
        )
    return False


def _raw_wire_text_offenders(
    tree: ast.AST, path: pathlib.Path, sinks: frozenset[str], field: str, *, named_arg: bool = False
) -> list[str]:
    """Flag a wire-visible result built with the raw text of an exception."""
    offenders: list[str] = []
    for node, callee in named_calls_to_any(tree, sinks):
        for kw in node.keywords:
            if kw.arg == field and _is_raw_exception_text(kw.value, tree, named_arg=named_arg):
                offenders.append(offender_at(path, node, f"{callee}({field}=<raw exception text>)"))
    return offenders


NO_RAW_EXCEPTION_TEXT_IN_RESULT_ERROR_FIELD = Rule(
    name="no-raw-exception-text-in-result-error-field",
    find=_raw_wire_text_offenders,
    kwargs_for=lambda relative: {"sinks": _RESULT_ERROR_SINKS, "field": "error"},
    summary="classify via classify_error_code, never raw exception text",
    scope=error_door_trees,
    surface=_ERROR_DOOR_SURFACE_PATHS,
    bite=lambda: (
        # ``str(exc)`` on a direct result construction, and the same through the sanctioned primitive -- both
        # sinks carry the raw text verbatim.
        Bites("def f(exc):\n    return CrawlResult(error=str(exc))\n", "raw exception text"),
        Bites("def f(exc):\n    return terminal_crawl_result(error=str(exc))\n", "raw exception text"),
        # An f-string interpolating the exception is the leak in disguise.
        Bites("def f(error):\n    return CrawlResult(error=f'failed: {error}')\n", "raw exception text"),
        Bites("def f(e):\n    return CrawlResult(error=repr(e))\n", "raw exception text"),
    ),
    clean=lambda: (
        # The classified shape: an already-classified error reaches the wire.
        "def f(exc):\n    return terminal_crawl_result(error=classify_error_code(exc))\n",
    ),
)


NO_RAW_EXCEPTION_TEXT_IN_TOOL_RESULT = Rule(
    name="no-raw-exception-text-in-tool-result",
    find=_raw_wire_text_offenders,
    kwargs_for=lambda relative: {"sinks": _TOOL_ERROR_SINKS, "field": "text", "named_arg": True},
    summary="route ValueError through the renderer, never raw str(error) in ToolResult.text",
    scope=error_door_trees,
    surface=_ERROR_DOOR_SURFACE_PATHS,
    bite=lambda: (
        Bites(
            "def f(error):\n    return ToolResult(text=str(error), is_error=True)\n",
            "raw exception text",
        ),
        Bites(
            "def f(cause):\n    return ToolResult(text=str(cause), is_error=True)\n",
            "raw exception text",
        ),
        Bites(
            "def f(other):\n    return ToolResult(text=str(other.message), is_error=True)\n",
            "raw exception text",
        ),
    ),
    clean=lambda: (
        "def f(rendered):\n    return ToolResult(text=str(rendered.message), is_error=True)\n",
        "def g(error):\n"
        "    return tool_error_result(ValidationRefusal('validation_error', validation_message(error)))\n",
    ),
)


# Derived scan roots (never hand-listed): REST api, core orchestration, core transport.
_INV_B_ROOTS = (REST_ROOT / "api", APP_ROOT / "orchestration", TRANSPORT_DIR)


def _scope_roots(roots: tuple[pathlib.Path, ...], *, exclude: frozenset[str]):
    skip = frozenset(exclude)
    for root in roots:
        yield from trees_excluding(root, *skip)


_INV_B_SURFACE_PATHS = tuple(p for p, _ in _scope_roots(_INV_B_ROOTS, exclude=frozenset()))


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
        if (
            _is_classification_ctor(tree, node)
            and node.args
            and isinstance(node.args[0], ast.Constant)
            and isinstance(node.args[0].value, str)
        ):
            out.append(node.args[0])
    return out


def _broad_except_classification_offenders(tree: ast.Module, path: pathlib.Path) -> list[str]:
    offenders: list[str] = []
    for tr in try_blocks(tree):
        for h in tr.handlers:
            if not _is_broad_except(h):
                continue
            for node in ast.walk(h):
                for lit in _classification_literal_nodes(tree, node):
                    offenders.append(
                        offender_at(
                            path,
                            lit,
                            f"broad except maps classification to string literal {lit.value!r}; "
                            "use a Classification member reference",
                        )
                    )
                if (
                    isinstance(node, ast.Assign)
                    and len(node.targets) == 1
                    and isinstance(node.targets[0], ast.Name)
                    and node.targets[0].id == "classification"
                    and isinstance(node.value, ast.Constant)
                    and isinstance(node.value.value, str)
                ):
                    offenders.append(
                        offender_at(
                            path,
                            node.value,
                            f"broad except maps classification to string literal {node.value.value!r}; "
                            "use a Classification member reference",
                        )
                    )
    return offenders


NO_GENERIC_CLASSIFICATION_STRING_IN_BROAD_EXCEPT = Rule(
    name="no-generic-classification-string-in-broad-except",
    find=_broad_except_classification_offenders,
    summary="a broad except must use a Classification member, not a generic bucket string",
    excludes=_BROAD_EXCEPT_CLASSIFICATION_SANCTIONED,
    scope=lambda *, exclude: _scope_roots(_INV_B_ROOTS, exclude=exclude),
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
_INV_D_SURFACE_PATHS = tuple(p for p, _ in _scope_roots(_INV_D_ROOTS, exclude=frozenset()))
_IO_DEADLINE_SANCTIONED: frozenset[str] = frozenset()


def _io_await_names(loop_node: ast.AST) -> list[tuple[int, str]]:
    names: list[tuple[int, str]] = []
    for n in ast.walk(loop_node):
        if isinstance(n, ast.Await) and isinstance(n.value, ast.Call):
            call = n.value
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

    for n in ast.walk(loop_node):
        if isinstance(n, ast.Await) and isinstance(n.value, ast.Call):
            call = n.value
            if isinstance(call.func, ast.Name) and call.func.id == "wait_for":
                if any(_is_computed(kw.value) for kw in call.keywords if kw.arg == "timeout"):
                    return True
                if any(_is_computed(a) for a in call.args):
                    return True
    return False


def _deadline_loop_offenders(tree: ast.Module, path: pathlib.Path) -> list[str]:
    offenders: list[str] = []
    for node in ast.walk(tree):
        if not isinstance(node, (ast.While, ast.AsyncFor)):
            continue
        if not _io_await_names(node):
            continue
        if _has_deadline_precheck(node) or _has_computed_wait_for(node):
            continue
        offenders.append(
            offender_at(
                path,
                node,
                "loop awaits I/O with no monotonic deadline or computed-remaining wait_for",
            )
        )
    return offenders


NO_UNBOUND_IO_WAIT_LOOP = Rule(
    name="no-unbound-io-wait-loop",
    find=_deadline_loop_offenders,
    summary="a loop awaiting I/O must carry a monotonic deadline or computed-remaining wait_for",
    excludes=_IO_DEADLINE_SANCTIONED,
    scope=lambda *, exclude: _scope_roots(_INV_D_ROOTS, exclude=exclude),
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
        NO_RAW_EXCEPTION_TEXT_IN_RESULT_ERROR_FIELD,
        NO_RAW_EXCEPTION_TEXT_IN_TOOL_RESULT,
        NO_GENERIC_CLASSIFICATION_STRING_IN_BROAD_EXCEPT,
        NO_UNBOUND_IO_WAIT_LOOP,
    )
)


def test_no_rule_violations():
    """Every HTTP error body flows through error_envelope/http_error."""
    RULES.check_all_clean()


def test_rules_have_working_bites():
    """Each declared bite must fire, or its rule enforces nothing."""
    RULES.check_all_bite()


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
