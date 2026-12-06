"""The log-traceback and display-door barriers: raw ``exc_info`` is never a sink's shape.

#1995: the rendered JSON line was clean (the formatter redacts per line) while the raw tuple
reached every non-project handler verbatim, so a sink ships ``extra={"traceback": ...}``.
"""

from __future__ import annotations

import ast
import pathlib

from tests._walk_primitives import read_file_text, scan_findings
from utils.paths import TESTS_DIR

#: The caller-visible door: masking only, controls intact, so a log line must never use it.
DISPLAY_DOOR = "mask_urls_for_display"

#: Modules that build a logger; a display-door call here is a log line with no escaping.
_LOGGER_NAMES = ("logger", "_logger", "log")

#: The test tree is out of scope by design: a test may emit a foreign-shaped record to prove
#: the formatter tolerates one; ``tests/test_logging_config.py`` pins that tolerance.
_TESTS_ROOT = pathlib.Path(TESTS_DIR).resolve()


def _shipped(path: pathlib.Path) -> bool:
    """True for a module this project ships (every scanned root but the test tree)."""
    return _TESTS_ROOT not in path.resolve().parents


def _raises_exc_info(path: pathlib.Path) -> list[tuple[int, str]]:
    """Every ``logger.exception(...)`` call: the shape that ships a raw tuple.

    ``Future.exception()`` and ``Task.exception()`` are accessors, not sinks, so only a
    logger receiver counts: a name from ``_LOGGER_NAMES`` or a fresh ``getLogger(...)``.
    """
    if not _shipped(path):
        return []
    found: list[tuple[int, str]] = []
    for node in ast.walk(ast.parse(read_file_text(path))):
        if not (
            isinstance(node, ast.Call)
            and isinstance(node.func, ast.Attribute)
            and node.func.attr == "exception"
        ):
            continue
        receiver = node.func.value
        named_logger = isinstance(receiver, ast.Name) and receiver.id in _LOGGER_NAMES
        fresh_logger = (
            isinstance(receiver, ast.Call)
            and isinstance(receiver.func, ast.Attribute)
            and receiver.func.attr == "getLogger"
        )
        if named_logger or fresh_logger:
            found.append((node.lineno, "logger.exception(...) ships a raw exc_info tuple"))
    return found


def _display_door_in_a_logging_module(path: pathlib.Path) -> list[tuple[int, str]]:
    """Display-door call sites in a module that also builds a logger."""
    tree = ast.parse(read_file_text(path))
    calls: list[int] = []
    builds_logger = False
    for node in ast.walk(tree):
        if isinstance(node, ast.Call):
            func = node.func
            if isinstance(func, ast.Name) and func.id == DISPLAY_DOOR:
                calls.append(node.lineno)
            elif isinstance(func, ast.Attribute) and func.attr == DISPLAY_DOOR:
                calls.append(node.lineno)
            elif isinstance(func, ast.Attribute) and func.attr == "getLogger":
                builds_logger = True
        if isinstance(node, ast.Name) and node.id in _LOGGER_NAMES and isinstance(node.ctx, ast.Store):
            builds_logger = True
    if not builds_logger:
        return []
    return [(line, f"{DISPLAY_DOOR}(...) in a module that logs") for line in calls]


def test_no_sink_logs_a_raw_exc_info_tuple() -> None:
    """Every failure sink ships the shared traceback STRING: ``exc_info`` hands a
    non-project handler the tuple it renders verbatim, so one site re-opens the barrier.
    """
    offenders = scan_findings(_raises_exc_info)
    assert not offenders, (
        "log a redacted traceback string via extra={TRACEBACK: redact_traceback(exc)} instead of "
        "a raw exc_info tuple, or a non-project handler renders the credential: " + repr(offenders[:5])
    )


def test_the_caller_visible_door_is_never_called_from_a_module_that_logs() -> None:
    """The display door keeps controls; a log line must flatten them, so a logging module
    calls ``redact_urls_in_text`` instead. Same bytes for a caller, unforgeable for a log.
    """
    offenders = scan_findings(_display_door_in_a_logging_module)
    assert not offenders, (
        "a module that builds a logger calls the caller-visible door; a log sink needs "
        "redact_urls_in_text so a raw newline cannot forge a record: " + repr(offenders[:5])
    )
