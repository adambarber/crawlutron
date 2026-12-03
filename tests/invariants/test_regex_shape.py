r"""Backtracking gate: \s*(<class>)\s* where the class also matches \s lets
both quantifiers claim the same chars -> O(n^2). Fix: exclude whitespace from
the class, e.g. [^<\s]+ instead of [^<]+."""

from __future__ import annotations

import ast
import pathlib
import re as _re

from tests._walk_primitives import offender_at
from tests._walk_readers import call_nodes
from tests._walk_resolution import resolved_call_name, string_argument
from tests.chokepoint_paths import APP_ROOTS
from tests.chokepoint_walks import trees_under
from tests.rules import Registry, Rule, Trips

#: A simple bracketed character class [ ... ].
_CLASS_RE = _re.compile(r"\[[^\]]*\]")


def _class_permits_whitespace(char_class: str) -> bool:
    r"""True when ``[...]`` matches whitespace: ``[^<]`` permits, ``[^<\s]``
    does not (safe). ``\\S`` inside a negated class matches whitespace."""
    body = char_class[1:-1]
    negated = body.startswith("^")
    if negated:
        body = body[1:]
    has_ws = "\\s" in body
    has_non_ws = "\\S" in body
    literal_ws = any(ch in body for ch in " \t\n\r")
    if negated:
        if has_non_ws:
            return True  # [^\S] matches whitespace
        if has_ws:
            return False  # [^<... \s ...] excludes whitespace
        return True  # [^<] matches whitespace
    return has_ws or literal_ws


def _class_spans(body: str) -> list[tuple[int, int]]:
    """Span of each bracketed class ``[..]`` in ``body``."""
    spans: list[tuple[int, int]] = []
    i = 0
    while i < len(body):
        if body[i] == "[":
            j = body.index("]", i + 1)
            spans.append((i, j + 1))
            i = j + 1
        else:
            i += 1
    return spans


def _split_top_level_alternatives(body: str) -> list[str]:
    """Split a group body on top-level ``|`` (not inside ``[...]``)."""
    parts: list[str] = []
    current: list[str] = []
    in_class = False
    for ch in body:
        if ch == "[" and not in_class:
            in_class = True
            current.append(ch)
        elif ch == "]" and in_class:
            in_class = False
            current.append(ch)
        elif ch == "|" and not in_class:
            parts.append("".join(current))
            current = []
        else:
            current.append(ch)
    parts.append("".join(current))
    return parts


def _alternative_permits_whitespace(alt: str) -> bool:
    r"""True if one group alternative can match whitespace: bracketed class
    that permits it, bare dot, or \\s all flag; \\S, \\w, \\d and literals
    are quiet."""
    for class_match in _CLASS_RE.finditer(alt):
        if _class_permits_whitespace(class_match.group(0)):
            return True
    spans = _class_spans(alt)
    stripped: list[str] = []
    last = 0
    for start, end in spans:
        stripped.append(alt[last:start])
        last = end
    stripped.append(alt[last:])
    core = "".join(stripped)
    i = 0
    while i < len(core):
        if core[i] == "\\":
            i += 2
            continue
        if core[i] == ".":
            return True
        i += 1
    return "\\s" in core


def _scan_shape_groups(pattern: str) -> list[str]:
    """Bodies of each ``\\s*(...)`` group in ``pattern``, found by a stack scan
    that counts nesting. Escaped parens ``\\(`` ``\\)`` and bracketed classes
    ``[...]`` are skipped as literal."""
    bodies: list[str] = []
    i = 0
    n = len(pattern)
    while i < n:
        c = pattern[i]
        if c == "\\":
            i += 2
            continue
        if c == "[":
            i = pattern.index("]", i + 1) + 1
            continue
        if c == "(" and i >= 3 and pattern[i - 3 : i] == "\\s*":
            found = _group_body(pattern, i)
            if found is not None:
                body, end = found
                bodies.append(body)
                i = end
                continue
        i += 1
    return bodies


def _group_body(pattern: str, start: int) -> tuple[str, int] | None:
    """``pattern[start]`` is ``(``. Return ``(body, end_index)`` of the matching
    ``)``, or None when unbalanced."""
    depth = 1
    k = start + 1
    n = len(pattern)
    while k < n and depth > 0:
        c = pattern[k]
        if c == "\\":
            k += 2
            continue
        if c == "[":
            k = pattern.index("]", k + 1) + 1
            continue
        if c == "(":
            depth += 1
        elif c == ")":
            depth -= 1
        k += 1
    if depth == 0:
        return pattern[start + 1 : k - 1], k
    return None


def _innermost_body(body: str) -> str | None:
    """Body of the deepest nested parenthesized group in ``body``, or None."""
    depth = 0
    max_depth = 0
    start = -1
    end = -1
    i = 0
    n = len(body)
    while i < n:
        c = body[i]
        if c == "\\":
            i += 2
            continue
        if c == "[":
            i = body.index("]", i + 1) + 1
            continue
        if c == "(":
            depth += 1
            if depth > max_depth:
                max_depth = depth
                start = i
                end = -1
        elif c == ")":
            if depth == max_depth and end < 0 and start >= 0:
                end = i
            depth -= 1
        i += 1
    if start >= 0 and end > start:
        return body[start + 1 : end]
    return None


def _regex_shape_offenders(tree: ast.Module, path: pathlib.Path) -> list[str]:
    """Flag ``compile_bounded`` / ``regex.compile`` call sites whose literal first
    argument is ``\\s*(<group>)\\s*`` where the group can match whitespace.
    """
    out: list[str] = []
    for node in call_nodes(tree):
        name = resolved_call_name(tree, node)
        if name.rsplit(".", 1)[-1] not in {"compile_bounded", "compile"}:
            continue
        pattern = string_argument(node, 0)
        if pattern is None:
            continue
        try:
            _re.compile(pattern)
        except _re.error:
            continue
        for group_body in _scan_shape_groups(pattern):
            inner = _innermost_body(group_body)
            analyse = inner if inner is not None else group_body
            alternatives = _split_top_level_alternatives(analyse)
            if any(_alternative_permits_whitespace(alt) for alt in alternatives):
                out.append(
                    offender_at(
                        path,
                        node,
                        "quadratic regex shape: \\s*(<group>)\\s* where the group can "
                        "match whitespace lets both quantifiers claim the same characters "
                        "(O(n^2)); exclude whitespace, e.g. [^<\\s]+ instead of [^<]+, "
                        "or [\\S] instead of .",
                    )
                )
    return out


REGEX_SHAPE_SURFACE = tuple(path for root in APP_ROOTS for path, _ in trees_under(root))


REGEX_SHAPE_RULE = Rule(
    name="no-quadratic-regex-shape-admits-backtracking",
    find=_regex_shape_offenders,
    summary=(
        "\\s*(<group>)\\s* where the group can match whitespace lets both "
        "quantifiers claim the same characters -> O(n^2). The group may be a "
        "bracketed class ([^<], [^\\S]), a bare dot (.), or \\s. Nested groups "
        "are analysed at their innermost body. Fix: exclude whitespace, e.g. "
        "[^<\\s]+ instead of [^<]+."
    ),
    scope=lambda *, exclude: (
        (path, tree) for root in APP_ROOTS for path, tree in trees_under(root) if path.name not in exclude
    ),
    surface=REGEX_SHAPE_SURFACE,
    bite=lambda: (
        Trips('compile_bounded(r"(?i)<lastmod>\\s*([^<]+)\\s*</lastmod>")\n', count=1),
        Trips('compile_bounded(r"(?i)<loc>\\s*(.+?)\\s*</loc>")\n', count=1),
        Trips('compile_bounded(r"(?i)<lastmod>\\s*([^\\S]+)\\s*</lastmod>")\n', count=1),
        Trips('compile_bounded(r"(?i)<lastmod>\\s*(\\s+)\\s*</lastmod>")\n', count=1),
        Trips('compile_bounded(r"\\s*((.+))\\s*")\n', count=1),
        Trips('compile_bounded(r"\\s*(((a|.)+))\\s*")\n', count=1),
    ),
    clean=lambda: (
        'compile_bounded(r"(?i)<loc>\\s*([^<\\s]+)\\s*</loc>")\n',
        'compile_bounded(r"(?i)<lastmod>([^<]+)</lastmod>")\n',
        'compile_bounded(r"(?i)<lastmod>\\s*(\\S+)\\s*</lastmod>")\n',
        'compile_bounded(r"(?i)<lastmod>\\s*(\\w+)\\s*</lastmod>")\n',
        'compile_bounded(r"(?i)<lastmod>\\s*(\\d+)\\s*</lastmod>")\n',
        'compile_bounded(r"\\s*((\\S+))\\s*")\n',
        'compile_bounded(r"\\s*(\\(x\\))\\s*")\n',
    ),
)

RULES = Registry((REGEX_SHAPE_RULE,))


def test_no_quadratic_regex_shape_admits_backtracking():
    RULES.check_all_clean()


def test_regex_shape_rule_has_working_bite():
    RULES.check_all_bite()
