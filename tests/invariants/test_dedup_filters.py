"""Filters, pattern caches and comment blocks have one home."""

import ast
import io
import pathlib
import tokenize
from collections.abc import Iterable
from pathlib import Path

from tests.chokepoint_paths import APP_ROOT, relative_posix
from tests.chokepoint_walks import app_python_files, calls_named, comprehensions, offender_at
from tests.invariants._shared import _enclosing_defs
from tests.rules import Bites, Registry, Rule, Silent


def _reinline_js_endpoints_filter_offenders(tree: ast.AST, path: pathlib.Path) -> list[str]:
    """Flag the inlined endpoint-filter comprehension outside its chokepoint.

    The reinlined shape is a ``{**endpoint, "url": clean}`` comprehension -- a
    rewritten ``url`` key is what makes it an endpoint filter, not a copy.
    """
    offenders: list[str] = []
    for node in comprehensions(tree):
        elt = node.elt
        if not isinstance(elt, ast.Dict):
            continue
        if any(k is None for k in elt.keys) and any(
            isinstance(k, ast.Constant) and k.value == "url" for k in elt.keys
        ):
            offenders.append(
                offender_at(path, node, "inlined js_endpoints filter: use validation.filter_js_endpoints")
            )
    return offenders


_JS_EGRESS_ELSEWHERE = APP_ROOT / "transport" / "content_cache.py"


# The chokepoint's own comprehension really is the matched shape: the file exemption is what keeps the real
# tree clean, not a predicate that misses it.
_JS_ENDPOINTS_VALIDATION_SOURCE = (
    "def filter_js_endpoints(endpoints, *, resolve_against=None, policy=None):\n"
    "    return [\n"
    "        {**endpoint, 'url': clean.raw}\n"
    "        for endpoint in endpoints\n"
    "        if (clean := admit_or_none(endpoint)) is not None\n"
    "    ]\n"
)


JS_ENDPOINTS_FILTER_IS_NOT_REINLINED = Rule(
    name="js-endpoints-filter-is-not-reinlined",
    find=_reinline_js_endpoints_filter_offenders,
    summary="route endpoints through filter_js_endpoints",
    #: validation.py owns filter_js_endpoints; its comprehension is sanctioned.
    #: Declared here (not in the detector body) so the #1712 sweep checks relevance. #1725
    excludes=frozenset({"validation.py"}),
    bite=lambda: (
        Bites(
            "def f(endpoints, base):\n"
            '    return [{**e, "url": c} for e in endpoints\n'
            '           if (c := admit_or_none(e["url"])) is not None]\n',
            "filter_js_endpoints",
        ),
        # The detector genuinely matches the chokepoint's OWN comprehension too: the exemption is the path,
        # not a predicate that happens to miss it.
        Bites(
            _JS_ENDPOINTS_VALIDATION_SOURCE,
            "filter_js_endpoints",
            at=_JS_EGRESS_ELSEWHERE,
        ),
    ),
    clean=lambda: (
        "def f(endpoints, base):\n    return filter_js_endpoints(endpoints, resolve_against=base)\n",
        #: Proves the detector stays quiet on a non-violation source; placed at
        #: the default synthetic path so it is not collocated with the bite's at-path.
        Silent("result = filter_js_endpoints(endpoints)\n"),
    ),
)


# --- 4a: the robots matcher compiler is reachable only via its host cache ----

_ROBOTS_COMPILE = "_compile_robots_pattern"


_ROBOTS_COMPILE_HOME = "_RobotsPatternCache"


def _robots_compile_call_offenders(tree: ast.AST, path: pathlib.Path) -> list[str]:
    """``_compile_robots_pattern`` may be called only from ``_RobotsPatternCache.get``.

    A second caller reintroduces a process-global matcher cache keyed only on the
    pattern string -- so a hostile site spraying patterns controls the whole cache.
    """
    offenders: list[str] = []
    for node in calls_named(tree, _ROBOTS_COMPILE):
        scopes = _enclosing_defs(node, tree)
        if _ROBOTS_COMPILE_HOME in scopes and "get" in scopes[: scopes.index(_ROBOTS_COMPILE_HOME) + 1]:
            continue
        offenders.append(
            offender_at(
                path,
                node,
                f"{_ROBOTS_COMPILE} called outside {_ROBOTS_COMPILE_HOME}.get; route through "
                f"the per-host cache so a hostile robots.txt cannot evict another site's matchers",
            )
        )
    return offenders


ROBOTS_PATTERN_COMPILE_LIVES_BEHIND_THE_PER_HOST_CACHE = Rule(
    name="robots-pattern-compile-lives-behind-the-per-host-cache",
    find=_robots_compile_call_offenders,
    summary=(
        "Every caller reaches the pattern compiler through _RobotsPatternCache.get, "
        "so a hostile robots.txt spraying distinct patterns cannot evict another "
        "site's matchers from a global cache"
    ),
    bite=lambda: (
        # A direct caller -- exactly the shape that reintroduces a global, attacker-keyed matcher cache.
        Bites(
            "def f(pattern):\n    return _compile_robots_pattern(pattern)\n",
            "per-host cache",
        ),
        # A same-named method on any OTHER class is not the home.
        Bites(
            "class OtherCache:\n    def get(self, pattern):\n"
            "        return _compile_robots_pattern(pattern)\n",
            "per-host cache",
        ),
    ),
    clean=lambda: (
        # The sanctioned home passes.
        "class _RobotsPatternCache:\n"
        "    def get(self, host, pattern):\n"
        "        return _compile_robots_pattern(pattern)\n",
        # A nested helper inside the home class is still inside the home scope.
        "class _RobotsPatternCache:\n"
        "    def get(self, host, pattern):\n"
        "        def build():\n"
        "            return _compile_robots_pattern(pattern)\n"
        "        return build()\n",
    ),
    proof_path=APP_ROOT / "_synthetic.py",
)

_COMMENT_CLONE_MIN_LINES = 3


# Emitted after every comment-only line, and around indentation: none of them says anything about prose, so
# only a token that carries code ends a block.
_COMMENT_TRANSPARENT = frozenset(
    {tokenize.NL, tokenize.NEWLINE, tokenize.INDENT, tokenize.DEDENT, tokenize.ENDMARKER, tokenize.ENCODING}
)


def _comment_blocks(source: str) -> list[tuple[int, tuple[str, ...]]]:
    """``(first line, normalized text)`` for each run of consecutive comment lines.

    ``tokenize`` rather than a ``#`` search (a ``#`` in a string is not a
    comment); a blank line or statement ends a block rather than welding prose.
    """
    blocks: list[tuple[int, tuple[str, ...]]] = []
    lines: list[str] = []
    first_line = 0
    previous_end = 0

    def flush() -> None:
        nonlocal lines, first_line
        if lines:
            blocks.append((first_line, tuple(lines)))
            lines = []

    for token in tokenize.generate_tokens(io.StringIO(source).readline):
        if token.type == tokenize.COMMENT:
            text = " ".join(token.string.lstrip("#").split())
            if not text:
                continue
            if lines and token.start[0] != previous_end + 1:
                flush()
            if not lines:
                first_line = token.start[0]
            lines.append(text)
            previous_end = token.end[0]
        elif token.type not in _COMMENT_TRANSPARENT:
            flush()
    flush()
    return blocks


def _duplicated_comment_runs(
    sources: Iterable[tuple[Path, str]], *, minimum: int = _COMMENT_CLONE_MIN_LINES
) -> list[str]:
    """Comment blocks written twice in app/, with every site that repeats them.

    jscpd matches tokens, so a duplicated six-line WHY reads as zero clones and
    two copies can drift; comparison is whitespace-normalized, so re-indent matches.
    """
    sites: dict[tuple[str, ...], list[tuple[Path, int]]] = {}
    for path, source in sources:
        for line, block in _comment_blocks(source):
            if len(block) < minimum:
                continue
            sites.setdefault(block, []).append((path, line))
    return [
        " and ".join(f"{relative_posix(path)}:{line}" for path, line in found)
        + f" carry the same {len(block)}-line comment: {block[0]}"
        for block, found in sorted(sites.items())
        if len(found) > 1
    ]


def test_no_comment_block_is_written_twice():
    """packages/core/src/crawlutron/ states each multi-line WHY once, not once per call site."""
    offenders = _duplicated_comment_runs(
        (path, path.read_text(encoding="utf-8")) for path in app_python_files(exclude=frozenset())
    )
    assert not offenders, "comment blocks written more than once: " + ", ".join(offenders)


RULES = Registry(
    (
        JS_ENDPOINTS_FILTER_IS_NOT_REINLINED,
        ROBOTS_PATTERN_COMPILE_LIVES_BEHIND_THE_PER_HOST_CACHE,
    )
)


def test_no_rule_violations():
    RULES.check_all_clean()
