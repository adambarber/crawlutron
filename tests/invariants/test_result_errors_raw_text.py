"""Result and tool fields never carry the raw text of an exception."""

from __future__ import annotations

import ast
import pathlib

from tests._error_door_trees import error_door_trees
from tests.chokepoint_walks import named_calls_to_any, offender_at, resolved_expr_name
from tests.rules import Bites, Registry, Rule

_ERROR_DOOR_SURFACE_PATHS = tuple(path for path, _ in error_door_trees())

#: Every boundary construct that carries an ``error`` field onto the wire, not only the
#: envelopes a strategy builds: both REST wire models sat outside it.
_RESULT_ERROR_SINKS = frozenset(
    {
        "CrawlResult",
        "EngineCrawlResult",
        "TerminalResult",
        "terminal_crawl_result",
        "terminal_attempt",
        "UnifiedCrawlResult",
        "JobStatusResponse",
    }
)
_TOOL_ERROR_SINKS = frozenset({"ToolResult"})

_EXCEPTION_NAMES = frozenset({"error", "exc", "exception", "err"})
#: A parameter annotated as the classified error is already the field's declared type. The
#: licence is that annotation, never the name: an untyped ``error`` still bites.
_CLASSIFIED_ERROR_TYPES = frozenset({"CrawlError"})
_SANCTIONED_TOOL_TEXT_ARG = "rendered.message"  # resolved renderer message; never a name allowlist


def _declared_as_classified_error(tree: ast.AST, node: ast.Name) -> bool:
    """Whether ``node`` names a parameter annotated as the classified error model.

    Deliberately narrow: an ``except CrawlError as exc`` binder is not licensed (no live victim).
    """
    innermost: ast.FunctionDef | ast.AsyncFunctionDef | None = None
    for fn in ast.walk(tree):
        if not isinstance(fn, ast.FunctionDef | ast.AsyncFunctionDef):
            continue
        end = fn.end_lineno or fn.lineno
        if fn.lineno <= node.lineno <= end and (innermost is None or fn.lineno > innermost.lineno):
            innermost = fn
    if innermost is None:
        return False
    for arg in (*innermost.args.posonlyargs, *innermost.args.args, *innermost.args.kwonlyargs):
        if arg.arg != node.id or arg.annotation is None:
            continue
        parts = {part.strip() for part in ast.unparse(arg.annotation).split("|")} - {"None"}
        return parts <= _CLASSIFIED_ERROR_TYPES
    return False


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
    # A bare name is the same leak with the call stripped: the object lands in a
    # field declared as the classified error, and any serializer that prints it prints its message.
    return (
        isinstance(value, ast.Name)
        and value.id in _EXCEPTION_NAMES
        and not _declared_as_classified_error(tree, value)
    )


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
        # A bare exception name is the same leak with no call at all: the field
        # carries the object, and only ``str()`` of it ever reaches the wire.
        Bites("def f(exc):\n    return CrawlResult(error=exc)\n", "raw exception text"),
        # The same leak under the commonest name: an untyped ``error`` parameter,
        # not the classified model, so no annotation licence applies.
        Bites("def f(error):\n    return CrawlResult(error=error)\n", "raw exception text"),
        # An ``Exception``-typed parameter is still raw text; only CrawlError is quiet.
        Bites("def f(error: Exception):\n    return CrawlResult(error=error)\n", "raw exception text"),
        # The same leak through a boundary construct rather than a named envelope.
        Bites("def f(exc):\n    return EngineCrawlResult(error=str(exc))\n", "raw exception text"),
        Bites("def f(exc):\n    return TerminalResult(error=str(exc))\n", "raw exception text"),
        # Both REST wire models carry ``error: str | None`` and accept a plain string.
        Bites("def f(exc):\n    return UnifiedCrawlResult(error=str(exc))\n", "raw exception text"),
        Bites("def f(exc):\n    return JobStatusResponse(error=str(exc))\n", "raw exception text"),
    ),
    clean=lambda: (
        # The classified shape: an already-classified error reaches the wire.
        "def f(exc):\n    return terminal_crawl_result(error=classify_error_code(exc))\n",
        # The typed-error shape: a CrawlError model is the field's declared type,
        # not raw exception text (browser._failure_result passes it verbatim).
        "def g(error: CrawlError | None):\n    return terminal_crawl_result(error=error)\n",
        # A string variable is not an exception name, whatever it is called.
        "def h(some_str_var):\n    return CrawlResult(error=some_str_var)\n",
        # A stored row's own classified text, re-served by the status model.
        "def i(job):\n    return JobStatusResponse(error=job.error)\n",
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

RULES = Registry((NO_RAW_EXCEPTION_TEXT_IN_RESULT_ERROR_FIELD, NO_RAW_EXCEPTION_TEXT_IN_TOOL_RESULT))


def test_no_rule_violations():
    """No wire-visible result or tool field is built from raw exception text."""
    RULES.check_all_clean()


def test_rules_have_working_bites():
    """Each declared bite must fire, or its rule enforces nothing."""
    RULES.check_all_bite()
