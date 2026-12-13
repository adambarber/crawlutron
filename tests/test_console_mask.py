"""The console mask: a credential span on one line, redacted in one forward pass.

Every row here reads a behaviour of ``crawlutron.console`` on text a hostile service can
choose, so the module is kept apart from the parser/connection door beside it.
"""

from __future__ import annotations

import ast
import random

import pytest

from crawlutron.console import masked_text, without_userinfo
from tests._mask_oracle import legacy_masked_text
from tests._probe_counters import ProbedText
from tests._walk_primitives import discovered_files
from tests.chokepoint_paths import REPO_ROOT


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("http://user:secret@host:bad", "http://host:bad"),
        ("//user:secret@host:abc", "//host:abc"),
        ("user:secret@host:abc", "host:abc"),
        ("http://host:abc#frag@user:secret", "http://host:abc#frag@user:secret"),
        ("//host:abc#frag@user:secret", "//host:abc#frag@user:secret"),
        ("http://host:8765", "http://host:8765"),
    ],
)
def test_without_userinfo_strips_only_the_authority(text, expected):
    """The authority ends at /?#: a credential-looking fragment is not userinfo."""
    assert without_userinfo(text) == expected


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("user:secret @host", "[REDACTED]@host"),
        ("user:sec ret @host", "[REDACTED]@host"),
        ("user:secret  @host", "[REDACTED]@host"),
        ("user:secret: @host.com", "[REDACTED]@host.com"),
        ("user:secret:\t@host", "[REDACTED]@host"),
        ("user:secret:\u00a0@host", "[REDACTED]@host"),
        ("@evil.com", "[REDACTED]@evil.com"),
        ("@user", "@user"),
        ("note: @user", "note: @user"),
        ("note: user@example.com", "[REDACTED]@example.com"),
        ("http://host/@user", "http://host/@user"),
    ],
)
def test_masked_text_masks_the_whole_authority_and_leaves_prose(text, expected):
    """The span, not the word, is the unit: a split credential masks fully, prose stays."""
    assert masked_text(text) == expected


#: Bodies that pin each branch the mask has: prose '@', a stop, a marker, a credential.
_MASK_AGREEMENT_ROWS = (
    "",
    "@",
    "@@",
    "a@b",
    "@a@b",
    "a@b:c@d",
    "a:b@c:d@e:f@",
    "a://@b@c",
    "//@//@",
    "?@#@",
    "a b@c d@e",
    "user:secret@host",
    "http://user:secret@host/path",
    "https://a:b@host:8443/x?y@z",
    "prose @user",
    "email me: bob@example.com",
    "a:/b@c",
    "x:y/z@host q:r@host2",
    "u:se/cret@host",
    "user:sec ret@host",
    "a@b:c@d x:y@z",
    "c# [b\t.\x00\x00.\t:\t a@@c?]",
    "\u00fc#\t\n\x00\n ?\u4e2d?/...a.]\u00fc:c:\t\u00fc@b[\x00:@\u00fc",
    "user:\u00fcn\u00efc\u00f6de@host",
    "[::1]:80@x",
)

#: Two corpora: one prose-shaped, one where every character fights for the same span.
_MASK_ALPHABETS = ("abc@:/.?#[] \n\x00\t\u00fc\u4e2d", "@@::/ \t.a[b]")


def _seeded_texts(alphabet: str, seed: int, count: int) -> list[str]:
    """``count`` pseudo-random strings over ``alphabet`` with a pinned seed."""
    generator = random.Random(seed)
    return [
        "".join(generator.choice(alphabet) for _ in range(generator.randrange(0, 90))) for _ in range(count)
    ]


@pytest.mark.parametrize("alphabet", _MASK_ALPHABETS)
def test_the_one_pass_mask_agrees_with_the_frozen_algorithm(alphabet):
    """Randomized equivalence against the pre-rewrite algorithm, a second source.

    Killer mutant: a mask keeping a whitespace position it just removed (``spaces`` not
    popped), or an emitted mask left standing when a later '@' masks a wider span.
    """
    rows = list(_MASK_AGREEMENT_ROWS) + _seeded_texts(alphabet, seed=20261213, count=1500)
    mismatched = [text for text in rows if masked_text(text) != legacy_masked_text(text)]
    assert not mismatched, [(text, masked_text(text), legacy_masked_text(text)) for text in mismatched[:5]]
    assert any("[" in masked_text(text) for text in rows), "the corpus exercises no mask at all"


#: The probe input is non-masking: every '@' is a prose handle, so the old prefix re-scan
#: dominated and the measurement is about the algorithm, not about credential shapes.
def _many_at(length: int) -> str:
    """A ``length``-character text whose '@' are all prose handles, never a mask."""
    return (" @x" * (length // 3 + 1))[:length]


def _probe_counts(length: int) -> tuple[int, int]:
    """``(calls, characters read)`` for one mask of a ``length``-character many-'@' text."""
    text = ProbedText(_many_at(length))
    masked_text(text)
    return len(text.probes), sum(text.probes)


def test_the_mask_reads_each_character_a_bounded_number_of_times():
    """The mask is one forward pass: probes grow with the text, never with its square.

    Killer mutant: recomputing the authority span from index 0 for each '@' (the old
    ``_span_start``), which measures ~200 probe calls per character here, not ~2.
    """
    bounds = {length: _probe_counts(length) for length in (600, 1200, 2400, 4800)}
    assert all(calls and total for calls, total in bounds.values()), bounds
    over_budget = {length: counts for length, counts in bounds.items() if max(counts) > 8 * length}
    assert not over_budget, over_budget


#: A credential-dense corpus: one mask per 16 characters, so the mask count scales with
#: the text and any per-'@' re-scan is multiplied by it rather than hidden by rarity.
def _credential_dense(length: int) -> str:
    """A ``length``-character text that masks once per 16 characters."""
    return ("user:secret@host " * (length // 16 + 1))[:length]


def _dense_probe_counts(length: int) -> tuple[int, int]:
    """``(calls, characters read)`` for one pass over a ``length``-character masked text."""
    text = ProbedText(_credential_dense(length))
    masked_text(text)
    return len(text.probes), sum(text.probes)


def test_a_credential_dense_text_is_read_a_bounded_number_of_times():
    """Masks on every row still cost ~2 reads per character, so nothing re-scans them.

    Killer mutant: recomputing the authority span from index 0 for each '@' with masks
    present, which measures 9.4 -> 71.6 probe calls per character here, not ~2.
    """
    bounds = {length: _dense_probe_counts(length) for length in (300, 600, 1200, 2400)}
    assert all(calls and total for calls, total in bounds.values()), bounds
    over_budget = {length: counts for length, counts in bounds.items() if max(counts) > 3 * length}
    assert not over_budget, over_budget


#: Rebuild spellings the guard must refuse: each copies the line once per mask, hence quadratic.
#: The rule flags a loop assignment that reads the target's alias class, whatever spells it.
_REBUILD_SPELLINGS = """\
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
"""

#: The second QUIET decoy: an augmented counter is not an alias, so a later rebind is no copy.
_QUIET_COUNTERS = """\
def counted(text, ops):
    count = 0
    for start, at in ops:
        step = at - start
        count += step
        count = step + 1
    return count
"""

#: The sanctioned shape, kept as the row's QUIET decoy: slices into a list, joins once.
_ONE_PASS_EMIT = """\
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


#: The rule is spelling-free: reading a name in the target's alias class copies it, so f-strings,
#: ``+``, ``join``, annotated, walrus and destructuring binds are one shape; a bare rename is O(1).
def _alias_classes(loop: ast.AST) -> dict[str, str]:
    """Union-find over the loop's ``X = Y`` edges, so a one-hop rename is not a dodge.

    Only a plain rebind is an edge: ``count += step`` mutates, so aliasing it would falsely
    red a later ``count = step + 1``. Residual: ``masked += piece`` copies without reading.
    """
    parent: dict[str, str] = {}

    def find(name: str) -> str:
        parent.setdefault(name, name)
        root = name
        while parent[root] != root:
            root = parent[root]
        parent[name] = root
        return root

    for node in ast.walk(loop):
        if not isinstance(node, (ast.Assign, ast.AnnAssign, ast.NamedExpr)):
            continue
        for left, right in _alias_pairs(node):
            root_left, root_right = find(left), find(right)
            if root_left != root_right:
                parent[root_left] = root_right
    return {name: find(name) for name in parent}


def _alias_pairs(node: ast.AST) -> list[tuple[str, str]]:
    """The ``(target, source)`` renames one binding performs, unpacking a parallel tuple."""
    if not isinstance(node, (ast.Assign, ast.AnnAssign, ast.NamedExpr)):
        return []
    if isinstance(node, ast.Assign):
        if len(node.targets) != 1:
            return []
        target = node.targets[0]
    else:
        target = node.target
    value = node.value
    if isinstance(target, ast.Name) and isinstance(value, ast.Name):
        return [(target.id, value.id)]
    if isinstance(target, (ast.Tuple, ast.List)) and isinstance(value, (ast.Tuple, ast.List)):
        return [
            (left.id, right.id)
            for left, right in zip(target.elts, value.elts, strict=False)
            if isinstance(left, ast.Name) and isinstance(right, ast.Name)
        ]
    return []


def _target_names(target: ast.AST) -> list[str]:
    """The names a binding target carries, unpacking tuple, list and starred targets."""
    if isinstance(target, ast.Name):
        return [target.id]
    if isinstance(target, (ast.Tuple, ast.List)):
        return [name for item in target.elts for name in _target_names(item)]
    if isinstance(target, ast.Starred):
        return _target_names(target.value)
    return []


def _bound_names(node: ast.AST) -> list[str]:
    """The simple names an assignment of any kind binds, so no binding form hides a copy."""
    if isinstance(node, ast.Assign):
        return [name for target in node.targets for name in _target_names(target)]
    if isinstance(node, (ast.AugAssign, ast.AnnAssign, ast.NamedExpr)):
        return _target_names(node.target)
    return []


def _bound_value(node: ast.AST) -> ast.expr | None:
    """The value an assignment of any kind stores, or ``None`` for a bare annotation."""
    if isinstance(node, (ast.Assign, ast.AugAssign, ast.AnnAssign, ast.NamedExpr)):
        return node.value
    return None


def _per_match_rebuilds(source: str) -> list[int]:
    """The line numbers where a loop assignment reads its own alias class, so it recopies."""
    offences: set[int] = set()
    for loop in ast.walk(ast.parse(source)):
        if not isinstance(loop, (ast.For, ast.While)):
            continue
        classes = _alias_classes(loop)
        for node in ast.walk(loop):
            if not isinstance(node, (ast.Assign, ast.AugAssign, ast.AnnAssign, ast.NamedExpr)):
                continue
            value = _bound_value(node)
            names = _bound_names(node)
            if value is None or not names:
                continue
            assigned = {classes.get(name, name) for name in names}
            reads = {
                classes.get(part.id, part.id)
                for part in ast.walk(value)
                if isinstance(part, ast.Name) and isinstance(part.ctx, ast.Load)
            }
            if not assigned & reads:
                continue
            moved = {classes.get(name, name) for name in _top_level_names(value)}
            if assigned & reads <= moved:
                continue
            offences.add(node.lineno)
    return sorted(offences)


def _top_level_names(value: ast.expr) -> set[str]:
    """The names a pure move touches: the value itself, or one bare name per tuple element."""
    if isinstance(value, ast.Name):
        return {value.id}
    if isinstance(value, (ast.Tuple, ast.List)):
        return {item.id for item in value.elts if isinstance(item, ast.Name)}
    return set()


def _mask_shape(source: str) -> tuple[int, int]:
    """``(masked_text definitions, loops inside it)`` so a moved or emptied mask cannot pass."""
    defs = [
        node
        for node in ast.walk(ast.parse(source))
        if isinstance(node, ast.FunctionDef) and node.name == "masked_text"
    ]
    loops = [node for body in defs for node in ast.walk(body) if isinstance(node, (ast.For, ast.While))]
    return len(defs), len(loops)


def test_the_mask_never_rebuilds_the_whole_line_per_match():
    """The emitting phase appends slices to one list and joins once, never recopies per mask.

    Killer mutant: any loop assignment reading its target's alias class -- f-string, ``+``,
    ``join``, rename, annotated, walrus or destructuring bind -- so no binding is a dodge.
    """
    live = next(
        iter(
            discovered_files(
                REPO_ROOT / "packages/core/src/crawlutron", "console.py", include_content=True
            ).values()
        )
    )
    definitions, loops = _mask_shape(live)
    assert definitions == 1 and loops, "the mask moved out of console.py, or lost its loop"
    assert _per_match_rebuilds(live) == []
    spellings = _per_match_rebuilds(_REBUILD_SPELLINGS)
    assert spellings == [4, 11, 18, 25, 33, 41, 49, 56, 64, 73, 80, 88, 96, 105, 113], spellings
    assert _per_match_rebuilds(_ONE_PASS_EMIT) == []
    assert _per_match_rebuilds(_QUIET_COUNTERS) == []
