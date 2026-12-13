"""The spellings the emit guard must refuse, as data: one dodgy function each.

Split out of ``tests/test_console_mask.py`` at the 500-line ceiling. Every function here is
source text, never executed; the row parses it and asserts the offending lines it names.
"""

from __future__ import annotations

#: Rebuild spellings the guard must refuse: each copies the line once per mask, hence quadratic.
#: The rule flags a loop assignment that reads the target's alias class, whatever spells it.
REBUILD_SPELLINGS = """\
def f_string(text, ops):
    masked = text
    for start, at in ops:
        masked = f"{masked[:start]}{MARK}@{masked[at + 1:]}"
    return masked


def concatenation(text, ops):
    masked = text
    for start, at in ops:
        masked = masked[:start] + MARK + "@" + masked[at + 1:]
    return masked


def augmented(text, ops):
    masked = text
    for start, at in ops:
        masked += masked[at + 1:]
    return masked


def joined(text, ops):
    masked = text
    for start, at in ops:
        masked = "".join([masked[:start], MARK, "@", masked[at + 1:]])
    return masked


def appending(text, ops):
    masked = text
    for start, at in ops:
        piece = MARK + "@"
        masked = masked + piece
    return masked


def join_accumulator(text, ops):
    masked = text
    for start, at in ops:
        piece = MARK + "@"
        masked = "".join([masked, piece])
    return masked


def interpolated(text, ops):
    masked = text
    for start, at in ops:
        piece = MARK + "@"
        masked = f"{masked}{piece}"
    return masked


def list_accumulator(text, ops):
    pieces: list[str] = []
    for start, at in ops:
        pieces = pieces + [MARK + "@"]
    return "".join(pieces)


def aliased(text, ops):
    out = text
    for start, at in ops:
        prev = out
        out = prev + MARK + "@"
    return out


def ping_pong(text, ops):
    out = text
    for start, at in ops:
        other = out
        out = other
        out = out + MARK + "@"
    return out


def annotated(text, ops):
    masked: str = text
    for start, at in ops:
        masked: str = f"{masked[:start]}{MARK}@{masked[at + 1:]}"
    return masked


def annotated_alias(text, ops):
    out = text
    for start, at in ops:
        prev: str = out
        out = prev + MARK + "@"
    return out


def walrus(text, ops):
    masked = text
    for start, at in ops:
        piece = MARK + "@"
        if (masked := masked + piece):
            pass
    return masked


def destructured(text, ops):
    masked = text
    for start, at in ops:
        piece = MARK + "@"
        masked, _ = masked + piece, 0
    return masked


def destructured_alias(text, ops):
    out = text
    for start, at in ops:
        prev, _ = out, 0
        out = prev + MARK + "@"
    return out


def chained_alias(text, ops):
    out = text
    for start, at in ops:
        prev = other = out
        out = prev + MARK + "@"
    return out


def nested_destructured_alias(text, ops):
    out = text
    for start, at in ops:
        (prev, _), _ = (out, 0), 0
        out = prev + MARK + "@"
    return out


def starred_nested_alias(text, ops):
    out = text
    for start, at in ops:
        *prev, = (out,)
        out = prev[0] + MARK + "@"
    return out


def case_alias(text, ops):
    out = text
    for start, at in ops:
        match out:
            case prev:
                out = prev + MARK + "@"
    return out


def attribute_store_alias(text, ops):
    out = text
    for start, at in ops:
        self.prev = out
        out = self.prev + MARK + "@"
    return out


def subscript_store_alias(text, ops):
    out = text
    for start, at in ops:
        box["prev"] = out
        out = box["prev"] + MARK + "@"
    return out


def sequence_pattern_alias(text, ops):
    out = text
    for start, at in ops:
        match out:
            case [prev]:
                out = prev + MARK + "@"
    return out


def starred_value_move(text, ops):
    out = text
    for start, at in ops:
        (prev, *rest), _ = (out, *extra), 0
        out = prev + MARK + "@"
    return out
"""

#: The second QUIET decoy: an augmented counter is not an alias, so a later rebind is no copy.
QUIET_COUNTERS = """\
def counted(text, ops):
    count = 0
    for start, at in ops:
        step = at - start
        count += step
        count = step + 1
    return count
"""

#: The sanctioned shape, kept as the row's QUIET decoy: slices into a list, joins once.
ONE_PASS_EMIT = """\
def one_pass(text, ops):
    result: list[str] = []
    cursor = 0
    for start, at in ops:
        result.append(text[cursor:start])
        result.append(MARK + "@")
        cursor = at + 1
    result.append(text[cursor:])
    return "".join(result)
"""
