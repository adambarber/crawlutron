"""The log-traceback and display-door barriers: raw ``exc_info`` is never a sink's shape.

#1995: the rendered JSON line was clean (the formatter redacts per line) while the raw tuple
reached every non-project handler verbatim, so a sink ships ``extra={"traceback": ...}``.
"""

from __future__ import annotations

import ast
import pathlib

from tests._walk_primitives import read_file_text, scan_findings
from tests.chokepoint_paths import REPO_ROOT
from utils.paths import TESTS_DIR

#: The caller-visible door: masking only, controls intact, so a log line must never use it.
DISPLAY_DOOR = "mask_urls_for_display"

#: Modules that build a logger; a display-door call here is a log line with no escaping.
_LOGGER_NAMES = ("logger", "_logger", "log", "_log", "LOGGER", "logging")

#: The admission kernel sits below the URL door, so a formatted traceback there leaks.
_ADMIT_ROOT = "packages/crawlutron-admit/"

#: A formatted traceback is a string no door in the kernel can redact.
_FORMATTERS = frozenset({"format_exc", "format_exception"})

#: The kernel's remedy: the exception TYPE, which the URL door has no string to leak from.
_FORMATTED_IN_EXTRA = "a failure extra ships the exception TYPE, never a formatted traceback"

#: The test tree is out of scope by design: a test may emit a foreign-shaped record to prove
#: the formatter tolerates one; ``tests/test_logging_config.py`` pins that tolerance.
_TESTS_ROOT = pathlib.Path(TESTS_DIR).resolve()


def _shipped(path: pathlib.Path) -> bool:
    """True for a module this project ships (every scanned root but the test tree)."""
    return _TESTS_ROOT not in path.resolve().parents


def _is_get_logger(node: ast.AST) -> bool:
    """True for ``getLogger(...)`` and ``logging.getLogger(...)``."""
    if not isinstance(node, ast.Call):
        return False
    func = node.func
    if isinstance(func, ast.Name):
        return func.id == "getLogger"
    return isinstance(func, ast.Attribute) and func.attr == "getLogger"


def _logger_bound_names(tree: ast.Module) -> frozenset[str]:
    """Every name this module binds to a ``getLogger`` result: a target's id and attr alike."""
    names = set(_LOGGER_NAMES)
    for node in ast.walk(tree):
        if not isinstance(node, (ast.Assign, ast.AnnAssign)):
            continue
        value = node.value
        if value is None or not _is_get_logger(value):
            continue
        targets = node.targets if isinstance(node, ast.Assign) else [node.target]
        for target in targets:
            if isinstance(target, ast.Name):
                names.add(target.id)
            elif isinstance(target, ast.Attribute):
                names.add(target.attr)
    return frozenset(names)


def _logger_receiver(value: ast.AST, names: frozenset[str]) -> bool:
    """A receiver that reads as a logger, never a ``Future``/``Task`` ``.exception()`` accessor.

    The name is the assertion: a known spelling, a ``getLogger`` binding, or a ``*log`` suffix.
    """
    if isinstance(value, ast.Call):
        return _is_get_logger(value)
    if isinstance(value, ast.Name):
        return value.id in names
    if isinstance(value, ast.Attribute):
        return value.attr in names or value.attr.lower().endswith(("log", "logger"))
    return False


def _truthy_exc_info(call: ast.Call) -> bool:
    """A call passing ``exc_info`` anything but a literal ``False``/``None``."""
    return any(
        keyword.arg == "exc_info"
        and not (isinstance(keyword.value, ast.Constant) and not keyword.value.value)
        for keyword in call.keywords
    )


def _raises_exc_info(path: pathlib.Path) -> list[tuple[int, str]]:
    """Every raw-tuple sink: ``logger.exception(...)`` or any ``logger.*(..., exc_info=<truthy>)``.

    ``Future.exception()`` and ``Task.exception()`` are accessors, not sinks, so the receiver
    must read as a logger: a known spelling, a ``getLogger`` binding, or a ``*log`` suffix.
    """
    if not _shipped(path):
        return []
    tree = ast.parse(read_file_text(path))
    names = _logger_bound_names(tree)
    found: list[tuple[int, str]] = []
    for node in ast.walk(tree):
        if not (isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute)):
            continue
        func = node.func
        if not _logger_receiver(func.value, names):
            continue
        if func.attr == "exception":
            found.append((node.lineno, "logger.exception(...) ships a raw exc_info tuple"))
        elif _truthy_exc_info(node):
            found.append((node.lineno, f"logger.{func.attr}(..., exc_info=...) ships a raw traceback"))
    return found


def _admit_raw_traceback(path: pathlib.Path, base: pathlib.Path = REPO_ROOT) -> list[tuple[int, str]]:
    """``import traceback`` in the admission kernel, and any formatted traceback inside ``extra=``."""
    if not path.relative_to(base).as_posix().startswith(_ADMIT_ROOT):
        return []
    found: list[tuple[int, str]] = []
    for node in ast.walk(ast.parse(read_file_text(path))):
        if isinstance(node, ast.Import) and any(alias.name == "traceback" for alias in node.names):
            found.append((node.lineno, "the admission kernel cannot redact, so it refuses traceback"))
        elif isinstance(node, ast.ImportFrom) and node.module == "traceback":
            found.append((node.lineno, "the admission kernel cannot redact, so it refuses traceback"))
        elif isinstance(node, ast.keyword) and node.arg == "extra":
            found.extend(_formatted_traceback_in(node.value))
    return found


def _formatted_traceback_in(value: ast.AST) -> list[tuple[int, str]]:
    """Every ``format_exc``/``format_exception`` call inside one ``extra=`` payload."""
    found: list[tuple[int, str]] = []
    for node in ast.walk(value):
        if not isinstance(node, ast.Call):
            continue
        func = node.func
        name = func.id if isinstance(func, ast.Name) else getattr(func, "attr", "")
        if name in _FORMATTERS:
            found.append((node.lineno, _FORMATTED_IN_EXTRA))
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


def _module(*lines: str) -> str:
    """One probe module from explicit lines, so each shape stays readable and short."""
    return "\n".join(lines) + "\n"


#: One module per widened shape; each must red, or the rule has narrowed back silently.
_RAW_TUPLE_SHAPES: tuple[tuple[str, str], ...] = (
    ("logging.exception", _module("import logging", "", "", "def bad():", '    logging.exception("x")')),
    (
        "module LOGGER alias",
        _module(
            "import logging",
            "",
            "LOGGER = logging.getLogger(__name__)",
            "",
            "",
            "def bad():",
            '    LOGGER.exception("x")',
        ),
    ),
    (
        "module _log alias",
        _module(
            "import logging",
            "",
            "_log = logging.getLogger(__name__)",
            "",
            "",
            "def bad():",
            '    _log.exception("x")',
        ),
    ),
    (
        "self.logger attribute",
        _module(
            "import logging",
            "",
            "",
            "class C:",
            "    logger = logging.getLogger(__name__)",
            "",
            "    def bad(self):",
            '        self.logger.exception("x")',
        ),
    ),
    (
        "logger.warning exc_info",
        _module(
            "import logging",
            "",
            "logger = logging.getLogger(__name__)",
            "",
            "",
            "def bad():",
            '    logger.warning("x", exc_info=True)',
        ),
    ),
    (
        "log.error exc_info",
        _module(
            "import logging",
            "",
            "log = logging.getLogger(__name__)",
            "",
            "",
            "def bad(exc):",
            '    log.error("x", exc_info=exc)',
        ),
    ),
)

#: Accessors and an explicit opt-out: the shapes the rule must stay quiet on.
_QUIET_SHAPES: tuple[tuple[str, str], ...] = (
    ("future.exception", _module("def ok(future):", "    return future.exception()")),
    ("task.exception", _module("def ok(task):", "    return task.exception()")),
    (
        "exc_info=False",
        _module(
            "import logging",
            "",
            "logger = logging.getLogger(__name__)",
            "",
            "",
            "def ok():",
            '    logger.warning("x", exc_info=False)',
        ),
    ),
)


def test_every_raw_tuple_shape_is_detected_and_the_accessors_stay_quiet(tmp_path: pathlib.Path) -> None:
    """RED rows per shape and QUIET rows beside them: a narrowing either way fails here."""
    probe = tmp_path / "probe.py"
    for name, source in _RAW_TUPLE_SHAPES:
        probe.write_text(source, encoding="utf-8")
        assert _raises_exc_info(probe), f"{name} ships a raw tuple and was not detected"
    for name, source in _QUIET_SHAPES:
        probe.write_text(source, encoding="utf-8")
        assert not _raises_exc_info(probe), f"{name} is not a sink and must stay quiet"


def test_the_admission_kernel_ships_no_formatted_traceback() -> None:
    """The kernel sits below ``safe_url``, so a formatted traceback crosses it unredactable."""
    offenders = scan_findings(_admit_raw_traceback)
    assert not offenders, (
        "log failure_extra(error) (the exception TYPE) and never a formatted traceback: "
        + repr(offenders[:5])
    )


def test_the_admission_barrier_bites_only_inside_the_kernel(tmp_path: pathlib.Path) -> None:
    """A converted traceback in the kernel reds; the same source elsewhere stays quiet (path-exact)."""
    source = (
        "import logging\nimport traceback\n\nlogger = logging.getLogger(__name__)\n\n\n"
        "def bad():\n    try:\n        pass\n    except Exception:\n"
        '        logger.error("x", extra={"traceback": traceback.format_exc()})\n'
    )
    inside = tmp_path / _ADMIT_ROOT / "probe.py"
    inside.parent.mkdir(parents=True)
    inside.write_text(source, encoding="utf-8")
    found = _admit_raw_traceback(inside, base=tmp_path)
    assert [line for line, _ in found] == [2, 11], found
    outside = tmp_path / "packages" / "core" / "src" / "probe.py"
    outside.parent.mkdir(parents=True)
    outside.write_text(source, encoding="utf-8")
    assert not _admit_raw_traceback(outside, base=tmp_path)


def test_the_caller_visible_door_is_never_called_from_a_module_that_logs() -> None:
    """The display door keeps controls; a log line must flatten them, so a logging module
    calls ``redact_urls_in_text`` instead. Same bytes for a caller, unforgeable for a log.
    """
    offenders = scan_findings(_display_door_in_a_logging_module)
    assert not offenders, (
        "a module that builds a logger calls the caller-visible door; a log sink needs "
        "redact_urls_in_text so a raw newline cannot forge a record: " + repr(offenders[:5])
    )
