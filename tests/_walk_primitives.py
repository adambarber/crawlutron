"""Walk primitives: scopes, parents, line numbers and offenders."""

import ast
import copy
import fnmatch
import hashlib
import io
import os
import pathlib
import re
import tokenize
import weakref
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from functools import cache
from typing import Literal, overload

from scripts.git_files import run_git
from utils.paths import (
    ADMISSION_ROOT,
    APP_ROOT,
    APP_ROOTS,
    MCP_ROOT,
    PACKAGE_ROOTS,
    REPO_ROOT,
    REST_ROOT,
    SAFE_URL_ROOT,
    SCAN_ROOTS,
    TESTS_DIR,
    TRANSPORT_DIR,
    get_test_roots,
    import_roots,
    is_exempt,
    member_import_names,
    member_src_roots,
    package_roots,
    path_components,
    prepend_member_roots,
    python_bearing_roots,
    relative_posix,
    scan_roots,
    uv_workspace_members,
    workspace_package_dirs,
    workspace_project,
)

__all__ = [
    "ADMISSION_ROOT",
    "COMMAND_TOKENS",
    "canonical_tree",
    "APP_ROOT",
    "APP_ROOTS",
    "MCP_ROOT",
    "PACKAGE_ROOTS",
    "REST_ROOT",
    "REPO_ROOT",
    "SAFE_URL_ROOT",
    "SCAN_ROOTS",
    "TESTS_DIR",
    "TRANSPORT_DIR",
    "get_test_roots",
    "import_roots",
    "is_exempt",
    "member_import_names",
    "member_src_roots",
    "package_roots",
    "path_components",
    "prepend_member_roots",
    "python_bearing_roots",
    "reachable_command_texts",
    "read_file_text",
    "relative_posix",
    "scan_roots",
    "uv_workspace_members",
    "workspace_package_dirs",
    "workspace_project",
    "discovered_files",
    "scanned_files",
    "scan_findings",
]


# Directories never descended into during file discovery.
_SKIP_DIRECTORIES = frozenset(
    {".git", ".venv", "work", ".hardstand", "node_modules", ".pytest_cache", "__pycache__"}
)


@overload
def discovered_files(
    root: pathlib.Path, pattern: str, *, include_content: Literal[False] = False
) -> tuple[pathlib.Path, ...]: ...


@overload
def discovered_files(
    root: pathlib.Path, pattern: str, *, include_content: Literal[True]
) -> dict[pathlib.Path, str]: ...


def discovered_files(
    root: pathlib.Path, pattern: str, *, include_content: bool = False
) -> tuple[pathlib.Path, ...] | dict[pathlib.Path, str]:
    """Git-tracked files under ``root`` matching ``pattern``; skip dirs pruned.

    ``include_content=True`` returns ``{path: text}``; cached per ``(root, pattern,
    include_content)``. ``run_git`` keeps ambient ``GIT_*`` state out of the answer.
    """
    return _discovered_files(root, pattern, include_content=include_content)


def clear_discovery_cache() -> None:
    """Drop every memoized entry, so a row can poison ambient git state safely."""
    _discovered_files.cache_clear()


def _pattern_matches(relative: str, pattern: str) -> bool:
    """Whether one tracked path matches ``pattern``: a bare name at any depth, ``**`` crossing
    directories, and a single ``*`` staying inside one segment."""
    if "/" not in pattern:
        return pathlib.PurePosixPath(relative).match(pattern)
    segments, wanted = relative.split("/"), pattern.split("/")

    def match(index: int, position: int) -> bool:
        if position == len(wanted):
            return index == len(segments)
        if wanted[position] == "**":
            return match(index, position + 1) or (index < len(segments) and match(index + 1, position))
        return (
            index < len(segments)
            and fnmatch.fnmatchcase(segments[index], wanted[position])
            and match(index + 1, position + 1)
        )

    return match(0, 0)


def _index_is_empty(root: pathlib.Path) -> bool:
    """True only when git lists no path at all: a pathspec miss is not an empty index."""
    listed = run_git("ls-files", "-z", root=root)
    return listed is not None and not [name for name in listed.split(b"\0") if name]


@cache
def _discovered_files(
    root: pathlib.Path, pattern: str, *, include_content: bool = False
) -> tuple[pathlib.Path, ...] | dict[pathlib.Path, str]:
    """Cached body behind the overloads; only ``clear_discovery_cache`` reaches it."""
    keep: list[pathlib.Path] = []
    for dirpath, dirnames, filenames in os.walk(root, topdown=True):
        dirnames[:] = [d for d in dirnames if d not in _SKIP_DIRECTORIES]
        for name in filenames:
            path = pathlib.Path(dirpath) / name
            if _pattern_matches(path.relative_to(root).as_posix(), pattern):
                keep.append(path)
    if not (root / ".git").exists():
        selected = tuple(sorted(keep))
    else:
        listed = run_git("ls-files", pattern, root=root)
        if listed is None:
            selected = tuple(sorted(keep))
        else:
            tracked = set(listed.decode().splitlines())
            if keep and not tracked and _index_is_empty(root):
                raise RuntimeError(
                    f"git index enumerates nothing under {root}: {len(keep)} matching file(s) are on "
                    "disk but git tracks no path at all, so every derived scan would judge an empty "
                    "set and report success (#1876)"
                )
            selected = tuple(sorted(p for p in keep if p.relative_to(root).as_posix() in tracked))
    if include_content:
        return {path: path.read_text(encoding="utf-8") for path in selected}
    return selected


COMMAND_TOKENS = re.compile(r"[^\s\"';|&()<>]+")


def reachable_command_texts(run: str, root: pathlib.Path) -> list[str]:
    """An action's line plus every repo shell script it names, read through the door.

    A wrapper such as scripts/refresh_branch.sh runs git and pre-commit for the
    caller, so reading only the action's line would miss the chain it starts.
    """
    texts = [run]
    seen: set[pathlib.Path] = set()
    index = 0
    while index < len(texts):
        for token in COMMAND_TOKENS.findall(texts[index]):
            script = root / token
            if (token.endswith(".sh") or token.startswith("scripts/")) and script.is_file():
                if script not in seen:
                    seen.add(script)
                    texts.append(read_file_text(script, errors="replace"))
        index += 1
    return texts


def read_file_text(path: pathlib.Path, *, errors: str = "strict") -> str:
    """Read a file's text through the sanctioned door (tests._walk_primitives).

    A sweep that must survive one undecodable byte passes ``errors="replace"``
    and says so at the call site; the default stays loud.
    """
    return path.read_text(encoding="utf-8", errors=errors)


@dataclass(frozen=True)
class CacheMetadata:
    """The cache key's ingredients: which bytes, under which AST schema."""

    source_sha256: str
    ast_schema_version: str


def string_constants(tree: ast.AST) -> list[tuple[int, str]]:
    """Every string Constant with its line, including f-string literal fragments."""
    found: list[tuple[int, str]] = []
    for node in ast.walk(tree):
        if isinstance(node, ast.Constant) and isinstance(node.value, str):
            found.append((node.lineno, node.value))
        elif isinstance(node, ast.JoinedStr):
            for value in node.values:
                if isinstance(value, ast.Constant) and isinstance(value.value, str):
                    found.append((value.lineno, value.value))
    return found


def comment_lines(source: str) -> list[tuple[int, str]]:
    """Every comment token as ``(line, text)`` (tokenize: a # in a string is not one)."""
    return [
        (token.start[0], token.string)
        for token in tokenize.generate_tokens(io.StringIO(source).readline)
        if token.type == tokenize.COMMENT
    ]


# The node sequence of every root any detector has walked, keyed by the root's identity.
_NODES_BY_ROOT: weakref.WeakKeyDictionary[ast.AST, tuple[ast.AST, ...]] = weakref.WeakKeyDictionary()


# The same sequence, narrowed to one node kind, keyed by kind then root.
_NODES_BY_KIND: weakref.WeakKeyDictionary[ast.AST, dict[str, tuple[ast.AST, ...]]] = (
    weakref.WeakKeyDictionary()
)


# One canonical AST per (path, source digest); keyed on content, never (mtime, size).
# Rewrite preserving size/mtime re-parses from fresh bytes.
_PARSE_CACHE: dict[tuple[str, str], tuple[ast.Module, CacheMetadata]] = {}

# AST schema version - increment when AST structure expectations change
_AST_SCHEMA_VERSION = "3.12"


def parsed_source(source: str, filename: str = "<module>") -> ast.Module:
    """The single parse entry for source strings, including synthetic gate probes."""
    return ast.parse(source, filename=filename)


def _canonical_pair(path: pathlib.Path) -> tuple[ast.Module, CacheMetadata]:
    """Parse once per (path, digest); metadata lives on the canonical tree."""
    if not path.is_file():
        raise FileNotFoundError(f"ast requested for a nonexistent source file: {path}")
    source = path.read_text(encoding="utf-8")
    source_sha256 = hashlib.sha256(source.encode()).hexdigest()
    key = (str(path), source_sha256)
    cached = _PARSE_CACHE.get(key)
    if cached is None:
        tree = parsed_source(source, str(path))
        metadata = CacheMetadata(
            source_sha256=source_sha256,
            ast_schema_version=_AST_SCHEMA_VERSION,
        )
        object.__setattr__(
            tree,
            "_cache_metadata",
            {
                "source_sha256": metadata.source_sha256,
                "ast_schema_version": metadata.ast_schema_version,
            },
        )
        _PARSE_CACHE[key] = (tree, metadata)
        cached = _PARSE_CACHE[key]
    return cached


def canonical_tree(path: pathlib.Path) -> ast.Module:
    """The one shared read-only AST for `path`; callers must not mutate it."""
    return _canonical_pair(path)[0]


def _parsed_copy(path: pathlib.Path) -> ast.Module:
    """Private copy door for mutation-boundary tests; readers use canonical_tree."""
    return copy.deepcopy(canonical_tree(path))


def nodes_of(root: ast.AST) -> tuple[ast.AST, ...]:
    """``tuple(ast.walk(root))``, materialized once per root and shared.

    Without it 40 detectors re-walked every AST; sub-walks served by the same
    cache share most of all. Byte-for-byte what ``ast.walk`` yields."""
    cached = _NODES_BY_ROOT.get(root)
    if cached is None:
        cached = tuple(ast.walk(root))
        _NODES_BY_ROOT[root] = cached
    return cached


# ``id(node) -> parent`` for every node of one root, keyed by the root's identity on the same weak terms as
# _NODES_BY_ROOT.
_PARENTS_BY_ROOT: weakref.WeakKeyDictionary[ast.AST, dict[int, ast.AST]] = weakref.WeakKeyDictionary()


def enclosing_function(
    node: ast.AST, parents: dict[int, ast.AST]
) -> ast.FunctionDef | ast.AsyncFunctionDef | None:
    """The function that encloses `node`, or ``None`` if it is at module scope.

    :func:`parent_map` one level up; every "which function is this call in"
    detector wants it, and it was a three-line loop per detector."""
    owner = parents.get(id(node))
    while owner is not None and not isinstance(owner, (ast.FunctionDef, ast.AsyncFunctionDef)):
        owner = parents.get(id(owner))
    return owner


def parent_map(root: ast.AST) -> dict[int, ast.AST]:
    """``id(node) -> parent`` for every node in `root`, built once per root.

    :func:`nodes_of` one level down, keyed by ``id`` because that IS the
    question (``ast.AST`` hashes by identity anyway)."""
    cached = _PARENTS_BY_ROOT.get(root)
    if cached is None:
        cached = {id(child): parent for parent in nodes_of(root) for child in ast.iter_child_nodes(parent)}
        _PARENTS_BY_ROOT[root] = cached
    return cached


def lineno(node: ast.AST) -> int:
    """The source line of `node`.

    ``lineno`` lives on the ``expr``/``stmt`` subclasses, not on ``ast.AST``,
    so the one place that parses trees gets to claim it."""
    line = getattr(node, "lineno", None)
    if not isinstance(line, int):
        raise TypeError(f"{type(node).__name__} carries no lineno")
    return line


def _narrow(root: ast.AST, kind: str, *types: type[ast.AST]) -> tuple[ast.AST, ...]:
    """`nodes_of` filtered to `types`, cached under `kind`.

    Returns the base type because one cache cannot carry an element type per
    key; each walker re-asserts the isinstance to earn its precise return."""
    by_kind = _NODES_BY_KIND.get(root)
    if by_kind is None:
        by_kind = {}
        _NODES_BY_KIND[root] = by_kind
    found = by_kind.get(kind)
    if found is None:
        found = tuple(node for node in nodes_of(root) if isinstance(node, types))
        by_kind[kind] = found
    return found


def trees_under(directory: pathlib.Path) -> tuple[tuple[pathlib.Path, ast.Module], ...]:
    """``(path, tree)`` for every module under ``directory``, walked once.

    The same ownership as ``app_trees``: a tree re-read per detector is a
    tree each of them observed separately."""
    return _trees_under(directory)


def _walk_root_files(base: pathlib.Path, root: str) -> tuple[pathlib.Path, ...]:
    """Every .py under ``base / root`` (no ``__pycache__``), raising loud on a missing dir.

    The one per-root walk both declared_root_files and empty_scan_roots share; a gate
    walking nothing must fail loud, never green."""
    directory = base / root
    if not directory.is_dir():
        raise AssertionError(f"declared scan root does not exist: {root}/ (base {base})")
    return tuple(sorted(p for p in directory.rglob("*.py") if "__pycache__" not in p.parts))


@cache
def declared_root_files(root: str) -> tuple[pathlib.Path, ...]:
    """Every .py file under a declared repo-relative scan root; missing/empty FAILS LOUD. A gate iterating a
    nonexistent root is silently vacuous -- the app/ rename made the comment gate blind for months -- so a
    root resolving to nothing is a gate defect, never a green.
    """
    files = _walk_root_files(REPO_ROOT, root)
    if not files:
        raise AssertionError(f"declared scan root contains no .py files: {root}/ (gate would scan nothing)")
    return files


@cache
def scanned_files() -> tuple[pathlib.Path, ...]:
    """Every .py under the declared scan roots, via the cached vacuity-checked door."""
    return tuple(sorted(path for root in SCAN_ROOTS for path in declared_root_files(root)))


def scan_findings(detect: Callable[[pathlib.Path], Sequence[tuple[int, str]]]) -> list[str]:
    """`file:line detail` for every finding across all scanned files, one loop."""
    return [
        f"{path.relative_to(REPO_ROOT).as_posix()}:{line} {detail}"
        for path in scanned_files()
        for line, detail in detect(path)
    ]


def empty_scan_roots(roots: tuple[str, ...], base: pathlib.Path = REPO_ROOT) -> tuple[str, ...]:
    """Declared roots resolving to zero .py files under ``base``: the vacuity failure, named.

    A dead root would green whatever gate walks it, so it is the walk-vacuity gate's
    finding; a missing root dir raises instead of returning empty, itself a gate defect."""
    empty: list[str] = []
    for root in roots:
        if not _walk_root_files(base, root):
            empty.append(root)
    return tuple(empty)


@cache
def _trees_under(directory: pathlib.Path) -> tuple[tuple[pathlib.Path, ast.Module], ...]:
    return tuple((path, canonical_tree(path)) for path in sorted(directory.rglob("*.py")))


def file_tree(relative: str) -> tuple[pathlib.Path, ast.Module]:
    """Parse one module by its repo-relative path (e.g. crawlutron/service/webhooks.py)."""
    path = REPO_ROOT / relative
    return path, canonical_tree(path)


def offender(path: pathlib.Path, lineno: int, detail: str = "") -> str:
    """Format an offender as ``crawlutron/pkg/mod.py:lineno detail`` for messages."""
    label = f"{path.relative_to(REPO_ROOT)}:{lineno}"
    return f"{label} {detail}".strip()


def offender_at(path: pathlib.Path, node: ast.AST, *detail: str) -> str:
    """``offender`` reading the line number off the node, from message parts.

    The three-argument spelling wraps exactly when the message is longest, so
    twelve wrapped detectors read as clones; joining here keeps them one line."""
    return offender(path, lineno(node), "".join(detail))


def attribute_call_on(call: ast.Call, obj: str, attr: str) -> bool:
    """True if ``call`` is ``<obj>.<attr>(...)``."""
    return (
        isinstance(call.func, ast.Attribute)
        and call.func.attr == attr
        and isinstance(call.func.value, ast.Name)
        and call.func.value.id == obj
    )
