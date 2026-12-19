"""Render and validate the SSRF doc's symbol index from its citations.

Only ``symbol`` (``path:line``) is accepted; malformed shapes, ambiguous paths,
and dead lines are defects.
"""

from __future__ import annotations

import ast
import pathlib
import re
from functools import cache

from scripts.doc_blocks import bounds_or_problem, fenced_body, replace_fenced_body
from scripts.site.entry import run_as_program
from scripts.walk_primitives import discovered_files, read_file_text
from utils.paths import REPO_ROOT

DOC = REPO_ROOT / "docs" / "architecture-ssrf.md"
HEADER = "## Symbol index"
FENCE = "```"
#: The one line its compare mode prints when a citation cannot resolve.
DRIFT_VERDICT = "symbol index does not resolve against the live tree"
INDEX_DRIFT = "the rendered symbol index differs from the committed index"
_SOURCES = ("packages", "apps", "scripts", "tests")
_DEFINITIONS = (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)

#: The one accepted form: ``symbol`` immediately before ``(path:line)``.
_CITATION = re.compile(r"`([A-Za-z_][A-Za-z0-9_]*)`\s+\(`([A-Za-z0-9_./-]+\.py):(\d+)(?:-(\d+))?`\)")
#: Every ``*.py`` mention, backticked or not, gated for resolution and span bounds.
_MENTION = re.compile(r"`?([A-Za-z0-9_][A-Za-z0-9_./-]*\.py)(?::(\d+)(?:-(\d+))?)?`?")
_BEFORE_PATH = re.compile(
    r"(?<![A-Za-z0-9_])(?P<tick>`?)(?P<name>[A-Za-z_][A-Za-z0-9_]*)(?P=tick)(?![A-Za-z0-9_=/.]).{0,16}$"
)
_AFTER_PATH = re.compile(r"^.{0,16}?(?P<tick>`?)(?P<name>[A-Za-z_][A-Za-z0-9_]*)(?P=tick)(?![A-Za-z0-9_=/.])")

#: One attribution as the document writes it: ``(symbol, location, span)``.
Citation = tuple[str, str, tuple[int, ...]]
_INDEX_SYMBOL = re.compile(r"\| `([^`]+)` \|")

#: Expected line content for safety-critical citations. A shift in the cited
#: line (e.g. an added import) reds the gate instead of silently passing.
_CONTENT_PINS: dict[tuple[str, int], str] = {
    ("packages/core/src/crawlutron/orchestration/recursive.py", 173): "async def admit_recursive_batch(",
    ("packages/core/src/crawlutron/orchestration/recursive.py", 188): "async def _resource_admitted_batch(",
    ("packages/core/src/crawlutron/orchestration/recursive.py", 303): "state.page_count += 1",
    ("packages/core/src/crawlutron/orchestration/recursive_state.py", 64): "class CrawlState:",
    ("tests/transport/test_dns_cache.py", 31): "def test_resolve_pin_host_resolves_fresh_each_call(",
    ("tests/transport/test_dns_cache.py", 40): "calls.count == 2",
}


def _live_document_names() -> list[str]:
    """Every live markdown document: derived, not enumerated (_live_documents)."""
    from tests._workflow_documents import _live_documents

    return _live_documents()


def citation_documents() -> list[str]:
    """Live documents whose cells parse the ``symbol`` (``path:line``) form.

    Derived, not enumerated; prose-only docs stay outside the mechanical scope."""
    out: list[str] = []
    for name in _live_document_names():
        text = read_file_text(REPO_ROOT / name)
        if _CITATION.search(text):
            out.append(name)
    return sorted(out)


@cache
def _python_files() -> tuple[str, ...]:
    """Every tracked python file, repo-relative and sorted."""
    paths = [path for root in _SOURCES for path in discovered_files(REPO_ROOT / root, "*.py")]
    return tuple(sorted(path.relative_to(REPO_ROOT).as_posix() for path in paths))


def _tracked(location: str) -> tuple[str, ...]:
    """Every tracked file ``location`` names: an exact path, a path suffix, or a basename."""
    suffix = "/" + location.lstrip("/")
    return tuple(
        relative for relative in _python_files() if relative == location or relative.endswith(suffix)
    )


def _single_file(location: str) -> str | None:
    """The one tracked file a path names, or the defect sentence when it names none or many."""
    matches = _tracked(location)
    if len(matches) == 1:
        return None
    if not matches:
        return f"{location!r} names no tracked python file"
    return f"{location!r} is ambiguous ({', '.join(matches)}); cite the full path"


@cache
def _defined_lines(relative: str, symbol: str) -> tuple[int, ...]:
    """The line numbers ``symbol`` is defined or assigned at in one tracked module."""
    path = REPO_ROOT / relative
    if not path.is_file():
        return ()
    tree = ast.parse(read_file_text(path), filename=relative)
    lines = [node.lineno for node in ast.walk(tree) if isinstance(node, _DEFINITIONS) and node.name == symbol]
    lines.extend(_scoped_assignments(tree, symbol))
    return tuple(sorted(lines))


def _scoped_assignments(tree: ast.Module, symbol: str) -> list[int]:
    """Line numbers of every module- or class-level assignment to ``symbol``."""
    found: list[int] = []
    scopes: list[ast.Module | ast.ClassDef] = [
        tree,
        *(node for node in ast.walk(tree) if isinstance(node, ast.ClassDef)),
    ]
    for scope in scopes:
        for node in scope.body:
            if isinstance(node, ast.Assign) and _assigns(node, symbol):
                found.append(node.lineno)
            elif isinstance(node, ast.AnnAssign) and _declares(node, symbol):
                found.append(node.lineno)
    return found


def _declares(node: ast.AnnAssign, symbol: str) -> bool:
    """True when a module- or class-level annotated assignment binds ``symbol``."""
    return isinstance(node.target, ast.Name) and node.target.id == symbol


def _assigns(node: ast.Assign, symbol: str) -> bool:
    """True when a module-level assignment binds ``symbol`` as a plain name."""
    return any(isinstance(target, ast.Name) and target.id == symbol for target in node.targets)


def _fenced_body_safe(document: str) -> tuple[str | None, str | None]:
    """The document without its fenced index block and None, or (None, problem)."""
    marker = document.find(HEADER)
    if marker < 0:
        return document, None
    bounds, problem = bounds_or_problem(document, HEADER, FENCE)
    if bounds is None:
        return None, problem
    return document[:marker] + document[bounds[1] + len(FENCE) :], None


def _span(start: str, end: str) -> tuple[int, ...]:
    """The cited line span as one or two ints; empty when the citation carries no line."""
    if not start:
        return ()
    return (int(start),) if not end else (int(start), int(end))


def _span_text(span: tuple[int, ...]) -> str:
    """The span as the doc writes it: ``54`` or ``22-41``."""
    return "-".join(str(line) for line in span)


def citations(document: str) -> list[Citation]:
    """Every attribution the document makes, in doc order."""
    body, _ = _fenced_body_safe(document)
    return [
        (symbol, location, _span(start, end))
        for symbol, location, start, end in _CITATION.findall(body or document)
    ]


def _citation_defects(citation: Citation) -> list[str]:
    """Why one attribution is wrong: unresolvable, undefined symbol, or a dead line."""
    symbol, location, span = citation
    problem = _single_file(location)
    if problem is not None:
        return [f"{symbol}: {problem}"]
    relative = _tracked(location)[0]
    lines = _defined_lines(relative, symbol)
    if not lines:
        return [f"{relative} does not define {symbol!r}"]
    if span and not any(span[0] <= line <= span[-1] for line in lines):
        return [
            f"{relative} defines {symbol!r} at {', '.join(map(str, lines))}, not the cited {_span_text(span)}"
        ]
    return []


@cache
def _line_count(relative: str) -> int:
    """The number of lines in one tracked module."""
    return len(read_file_text(REPO_ROOT / relative).splitlines())


def _mention_defects(body: str) -> list[str]:
    """Every ``*.py`` mention that names no single tracked file or cites past its end."""
    out: list[str] = []
    mentions = {(path, end or start) for path, start, end in _MENTION.findall(body)}
    for location, last_line in sorted(mentions):
        problem = _single_file(location)
        if problem is not None:
            out.append(f"{location!r} names no single tracked file: {problem}")
            continue
        if last_line and int(last_line) > _line_count(_tracked(location)[0]):
            out.append(
                f"{location!r} is cited to line {last_line}, past its "
                f"{_line_count(_tracked(location)[0])} lines"
            )
    return out


def _symbol_like(name: str, backticked: bool, relative: str, document: str) -> bool:
    """Whether an adjacent identifier is a code symbol rather than a prose word."""
    return (
        backticked
        or (name[0].isupper() and any(char.isupper() for char in name[1:]))
        or "_" in name
        or bool(_defined_lines(relative, name))
        or (HEADER in document and f"| `{name}` |" in (index_block(document) or ""))
    )


def _shape_defects(document: str, body: str) -> list[str]:
    """Every line-bearing path beside a symbol that is not the exact accepted form."""
    accepted = [(hit.start(), hit.end()) for hit in _CITATION.finditer(body)]
    out: list[str] = []
    for hit in _MENTION.finditer(body):
        if any(start <= hit.start() < end for start, end in accepted):
            continue
        location, start, end = hit.group(1), hit.group(2), hit.group(3)
        before = _BEFORE_PATH.search(body[max(0, hit.start() - 80) : hit.start()])
        after = _AFTER_PATH.match(body[hit.end() : hit.end() + 80])
        if not (start or end) and not (
            (before is not None and before.group("tick")) or (after is not None and after.group("tick"))
        ):
            continue
        matches = _tracked(location)
        if len(matches) != 1:
            continue
        for token in (before, after):
            if token is not None and _symbol_like(
                token.group("name"), bool(token.group("tick")), matches[0], document
            ):
                out.append(f"{token.group(0)!r} is not the one citation form; write `symbol` (`path:line`)")
    return out


def _content_pin_defects(body: str) -> list[str]:
    """Citations whose line content must match the pinned expectation.

    Catches a ``path:line`` that is syntactically valid (file exists, line in
    range) but semantically wrong: the statement at that line changed.
    """
    out: list[str] = []
    _line_cache: dict[str, list[str]] = {}
    for hit in _MENTION.finditer(body):
        location, start, _end = hit.group(1), hit.group(2), hit.group(3)
        if not start:
            continue
        matches = _tracked(location)
        if len(matches) != 1:
            continue
        relative = matches[0]
        first = int(start)
        last = int(_end) if _end else first
        if not any((relative, line) in _CONTENT_PINS for line in range(first, last + 1)):
            continue
        if relative not in _line_cache:
            _line_cache[relative] = read_file_text(REPO_ROOT / relative).splitlines()
        lines = _line_cache[relative]
        for line in range(first, last + 1):
            pin = _CONTENT_PINS.get((relative, line))
            if pin is None:
                continue
            actual = lines[line - 1] if 1 <= line <= len(lines) else ""
            if pin not in actual:
                out.append(f"{relative}:{line} content {actual!r} does not contain pinned {pin!r}")
    return out


def _symbol_defects(document: str) -> list[str]:
    """Every reason the doc's attributions cannot resolve to one file at the cited line."""
    body, problem = _fenced_body_safe(document)
    if problem is not None:
        return [f"{DOC.name}: {problem}"]
    offenders = _shape_defects(document, body or document)
    offenders.extend(_mention_defects(body or document))
    offenders.extend(_content_pin_defects(body or document))
    for citation in citations(document):
        offenders.extend(_citation_defects(citation))
    return offenders


def _index_problem(document: str) -> str | None:
    """Why the committed symbol index disagrees with its render, or None when it matches."""
    if HEADER not in document:
        return None
    block = index_block(document)
    if block is None:
        return f"{DOC.name}: symbol-index block is missing"
    if block != render_index(document):
        return f"{DOC.name}: {INDEX_DRIFT}"
    return None


def defects(document: str) -> list[str]:
    """Every reason the doc's citations or its committed symbol index are not live."""
    offenders = _symbol_defects(document)
    problem = _index_problem(document)
    if problem is not None:
        offenders.append(problem)
    return offenders


def render_index(document: str) -> str:
    """The rendered symbol-index table body for the citations the doc makes."""
    _, problem = _fenced_body_safe(document)
    if problem is not None:
        return f"| **{DOC.name}: {problem}** | |"
    rows = ["| symbol | file |", "| --- | --- |"]
    pairs: set[tuple[str, str]] = set()
    for symbol, location, _span_value in citations(document):
        matches = _tracked(location)
        if len(matches) == 1:
            pairs.add((symbol, matches[0]))
        else:
            pairs.add((symbol, f"**unresolved: {location}**"))
    rows.extend(f"| `{symbol}` | `{relative}` |" for symbol, relative in sorted(pairs))
    return "\n".join(rows)


def index_block(document: str) -> str | None:
    """The index block already present in the document (its fenced body)."""
    return fenced_body(document, HEADER, FENCE)


def render_into(document: str) -> str | None:
    """The document with its symbol-index block replaced by the rendered table."""
    return replace_fenced_body(document, HEADER, FENCE, render_index(document))


def main(argv: list[str], document: pathlib.Path | None = None) -> int:
    """Print the rendered index (``--print``) and the defects, or rewrite the doc on ``--render``."""
    path = document or DOC
    text = read_file_text(path)
    offenders = defects(text)
    if "--render" in argv:
        blockers = _symbol_defects(text)
        if blockers:
            for blocker in blockers:
                print(blocker)
            return 1
        rendered = render_into(text)
        if rendered is None:
            print(f"{path.name}: {HEADER!r} block is missing")
            return 1
        before = set(_INDEX_SYMBOL.findall(index_block(text) or "")) if HEADER in text else set()
        after = set(_INDEX_SYMBOL.findall(render_index(text)))
        body, _ = _fenced_body_safe(text)
        dropped = {symbol for symbol in before - after if symbol in (body or "")} if body else set()
        if dropped:
            print(f"render would drop cited index rows: {sorted(dropped)}")
            return 1
        if _index_problem(text) is None:
            print(f"{path.name} is already live")
            return 0
        path.write_text(rendered, encoding="utf-8")
        print(f"rewrote {path}")
        return 0
    if "--print" in argv:
        print(render_index(text))
        return 0
    if offenders:
        print(f"{path.name}: {DRIFT_VERDICT}")
        for offender in offenders:
            print(offender)
        return 1
    print(f"{path.name} matches the generated symbol index")
    return 0


run_as_program(globals())
