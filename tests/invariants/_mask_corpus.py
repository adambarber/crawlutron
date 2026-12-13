"""One row per binding derivation the emit guard must follow, as data, never executed.

A row expected ``()`` is a measured boundary: a name crossing a call is out of reach, and an
exception binds the exception, so no name holding the line is carried.
"""

from __future__ import annotations

from dataclasses import dataclass

#: The emitting loop's skeleton: bind at line 4, recopy the line below it.
_HEAD = "def emit(text, ops):\n    out = text\n    for start, at in ops:\n"
_TAIL = "    return out\n"
_FIRST_BIND_LINE = 4

#: A bare loop has no ``for`` header, so its condition is the first line past the bind.
_CONDITION_HEAD = "def emit(text):\n    out = text\n"
_FIRST_CONDITION_LINE = 3

#: An accumulator seeded with a literal shares no name with its source, so only a self-read
#: of the target itself can red the row it drives.
_SEEDED_HEAD = 'def emit(text, ops):\n    out = ""\n    for start, at in ops:\n'


@dataclass(frozen=True)
class ShapeRow:
    """One binding form, its source, and the lines a recopy is expected on."""

    shape: str
    source: str
    expected: tuple[int, ...]


def _lines(bind: str) -> int:
    """How many lines ``bind`` occupies, so a row's expectation follows its own text."""
    return bind.count("\n")


#: Rows whose bind recopies the accumulator on its own last line.
_REBUILDS = {
    "rebuild-f-string": '        out = f"{out[:start]}{MARK}@{out[at + 1:]}"\n',
    "rebuild-plus": '        out = out[:start] + MARK + "@" + out[at + 1:]\n',
    "rebuild-join": '        out = "".join([out[:start], MARK, "@", out[at + 1:]])\n',
    "rebuild-augmented": "        out += out[at + 1:]\n",
    "rebuild-plain-plus": '        piece = MARK + "@"\n        out = out + piece\n',
}

#: Rows whose recopy is an augmented string assembly the target's own name never appears in.
_SEEDED_REBUILDS = {
    "rebuild-augmented-literal": '        out += "@"\n',
    "rebuild-augmented-slice": "        out += text[at + 1:]\n",
    "rebuild-augmented-f-string": '        out += f"{MARK}"\n',
    "rebuild-augmented-quadratic": '        out += text[cursor:start] + "@" + text[at + 1:]\n',
    "rebuild-augmented-mult": '        out *= "@"\n',
}

#: Rows that rename the accumulator first: the bind is a pure move, the line below recopies.
_RENAMES = {
    "rename-plain": "        prev = out\n",
    "rename-annotated": "        prev: str = out\n",
    "rename-chained": "        prev = other = out\n",
    "rename-destructured": "        prev, _ = out, 0\n",
    "rename-nested-deep": "        (prev, _), _ = (out, 0), 0\n",
    "rename-starred": "        *prev, = (out,)\n",
    "rename-starred-move": "        (prev, *rest), _ = (out, *extra), 0\n",
    "rename-walrus": "        if (prev := out):\n            pass\n",
    "rename-comprehension": "        prev = [seen for seen in (out,)][0]\n",
    "rename-indexed-display": "        prev = [out][0]\n",
    "rename-selected-index": "        prev = [MARK, out][1]\n",
    "rename-selected-dict": '        prev = {"a": out}["a"]\n',
    "rename-chained-subscript": '        prev = [["x", out]][0][1]\n',
}

#: Rows whose bind is a statement header, carrying the recopy inside its own block.
_HEADER_BINDS = {
    "bind-loop-target": "        for prev in (out,):\n            out = prev + MARK\n",
    "bind-for-tuple-target": "        for prev, _ in ((out, 0),):\n            out = prev + MARK\n",
    "bind-with-target": "        with out as prev:\n            out = prev + MARK\n",
    "bind-with-tuple-vars": "        with holder(out) as (prev, _):\n            out = prev + MARK\n",
    "bind-with-call": "        with holder(out) as prev:\n            out = prev + MARK\n",
    "bind-with-nullcontext": "        with nullcontext(out) as prev:\n            out = prev + MARK\n",
    "bind-match-capture": "        match out:\n            case prev:\n                out = prev + MARK\n",
    "bind-match-sequence": (
        "        match (out,):\n            case (prev,):\n                out = prev + MARK\n"
    ),
    "bind-match-sequence-capture": (
        "        match (out,):\n            case [prev]:\n                out = prev + MARK\n"
    ),
}

#: Rows whose bind is a loop condition, re-evaluated once per iteration.
_CONDITIONS = {
    "bind-while-walrus": "    while (out := out + MARK):\n        pass\n",
}

#: Rows the guard stays quiet on, each a measured boundary rather than an oversight.
_QUIET = {
    "quiet-object-store": "        self.prev = out\n        out = self.prev + MARK\n",
    "quiet-subscript-store": ('        box["prev"] = out\n        out = box["prev"] + MARK\n'),
    "quiet-except-name": (
        "        try:\n"
        "            probe(at)\n"
        "        except ValueError as prev:\n"
        "            out = prev + MARK\n"
    ),
    "quiet-except-carried": (
        "        try:\n            probe(at)\n        except W(out) as prev:\n            out = prev + MARK\n"
    ),
    "quiet-comprehension-other": "        prev = [other for seen in (out,)][0]\n        out = prev + MARK\n",
    "quiet-selected-negative": "        prev = (out, MARK)[-1]\n        out = prev + MARK\n",
    "quiet-chained-subscript-miss": "        prev = [[out]][5][0]\n        out = prev + MARK\n",
    "quiet-dict-non-str-key": "        prev = {1: out}[1]\n        out = prev + MARK\n",
    "quiet-dict-missing-key": '        prev = {"b": out}["a"]\n        out = prev + MARK\n',
    "quiet-call-rebind": "        out = probe(out)\n",
    "quiet-dict-rebind": "        out = {**out, at: MARK}\n",
    "quiet-augmented-name": "        out += piece\n",
    "quiet-augmented-item": '        box["prev"] += "@"\n',
    "quiet-augmented-keyed": '        out += table["size"]\n',
    "quiet-augmented-call": "        out += probe(at)\n",
    "quiet-call-interior": '        out += probe("@")\n',
    "quiet-multiplied-counter": "        out *= 2\n",
}


def _rebuild_row(shape: str, bind: str) -> ShapeRow:
    """A row whose bind is itself the recopy: the offending line is the bind's last."""
    return ShapeRow(shape, _HEAD + bind + _TAIL, (_FIRST_BIND_LINE + _lines(bind) - 1,))


def _recopy_row(shape: str, bind: str) -> ShapeRow:
    """A row whose bind is a pure move and whose recopy is the line after it."""
    source = _HEAD + bind + "        out = prev + MARK\n" + _TAIL
    return ShapeRow(shape, source, (_FIRST_BIND_LINE + _lines(bind),))


def _header_row(shape: str, bind: str) -> ShapeRow:
    """A row whose header bind carries the recopy in its own block."""
    return ShapeRow(shape, _HEAD + bind + _TAIL, (_FIRST_BIND_LINE + _lines(bind) - 1,))


def _seeded_row(shape: str, bind: str) -> ShapeRow:
    """A row whose accumulator starts empty, so its recopy is visible through no alias."""
    return ShapeRow(shape, _SEEDED_HEAD + bind + _TAIL, (_FIRST_BIND_LINE + _lines(bind) - 1,))


def _condition_row(shape: str, bind: str) -> ShapeRow:
    """A row whose bind is a loop condition: the walrus re-evaluates once per iteration."""
    return ShapeRow(shape, _CONDITION_HEAD + bind + _TAIL, (_FIRST_CONDITION_LINE,))


#: The rule's one safe-direction false positive, pinned so any narrowing is deliberate:
#: arithmetic ``+`` on a counter reads as a join and goes loud instead of quiet.
_FALSE_POSITIVES = {
    "arithmetic-counter-rebind": "        count = 0\n        for k in ops:\n            count = count + 1\n",
}


def _arithmetic_row(shape: str, bind: str) -> ShapeRow:
    """A row the rule reds although the value is arithmetic, not a string rebuild."""
    return ShapeRow(shape, _HEAD + bind + _TAIL, (_FIRST_BIND_LINE + _lines(bind) - 1,))


def shape_rows() -> tuple[ShapeRow, ...]:
    """Every row, in a fixed order so the shapes a report lists are stable."""
    return (
        *(_rebuild_row(shape, bind) for shape, bind in _REBUILDS.items()),
        *(_seeded_row(shape, bind) for shape, bind in _SEEDED_REBUILDS.items()),
        *(_recopy_row(shape, bind) for shape, bind in _RENAMES.items()),
        *(_header_row(shape, bind) for shape, bind in _HEADER_BINDS.items()),
        *(_condition_row(shape, bind) for shape, bind in _CONDITIONS.items()),
        *(ShapeRow(shape, _HEAD + bind + _TAIL, ()) for shape, bind in _QUIET.items()),
        *(_arithmetic_row(shape, bind) for shape, bind in _FALSE_POSITIVES.items()),
    )


#: The sanctioned one-pass shape: slices into a list, one join at the end.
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

#: An augmented counter is not an alias: ``count += step`` mutates, so a later rebind is no copy.
QUIET_COUNTERS = """\
def counted(text, ops):
    count = 0
    for start, at in ops:
        step = at - start
        count += step
        count = step + 1
    return count
"""
