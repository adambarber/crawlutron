"""Filesystem and AST doors a ``scripts`` consumer can use without importing tests.

Every tree walk and file listing is memoized here, and each memo has a reset door,
because a cache keyed on a path cannot notice that the path changed underneath it.
"""

import ast
import copy
import fnmatch
import hashlib
import os
import pathlib
import sys
import threading
import weakref
from collections import OrderedDict
from collections.abc import Mapping
from functools import lru_cache
from types import MappingProxyType
from typing import Literal, overload

from scripts.git_files import run_git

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
) -> Mapping[pathlib.Path, str]: ...


def discovered_files(
    root: pathlib.Path, pattern: str, *, include_content: bool = False
) -> tuple[pathlib.Path, ...] | Mapping[pathlib.Path, str]:
    """Git-tracked files under ``root`` matching ``pattern``; skip dirs pruned.

    ``include_content=True`` returns a read-only ``{path: text}`` mapping; cached per
    ``(root, pattern, include_content)``. ``run_git`` keeps ambient ``GIT_*`` state out.
    """
    return _discovered_files(root, pattern, content=include_content)


def clear_discovery_cache() -> None:
    """Drop every discovery memo entry and its byte accounting."""
    global _DISCOVERY_CACHE_BYTES
    with _DISCOVERY_CACHE_LOCK:
        _DISCOVERY_CACHE.clear()
        _DISCOVERY_CACHE_BYTES = 0


def files_on_disk(root: pathlib.Path, pattern: str) -> tuple[pathlib.Path, ...]:
    """Every file under ``root`` matching ``pattern`` on disk, tracked or not.

    ``discovered_files`` answers what git tracks; an artifact directory is
    untracked, so only the filesystem itself can list its reports.
    """
    return tuple(sorted(_matching_files_on_disk(root, pattern)))


def _matching_files_on_disk(root: pathlib.Path, pattern: str) -> list[pathlib.Path]:
    """Every file under ``root`` the pattern names, walked once with skip dirs pruned."""
    if root.is_file():
        return [root] if _pattern_matches(root.name, pattern) else []
    keep: list[pathlib.Path] = []
    for dirpath, dirnames, filenames in os.walk(root, topdown=True):
        dirnames[:] = [d for d in dirnames if d not in _SKIP_DIRECTORIES]
        for name in filenames:
            path = pathlib.Path(dirpath) / name
            if _pattern_matches(path.relative_to(root).as_posix(), pattern):
                keep.append(path)
    return keep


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


# Discovery memo bounds: entries LRU-evict oldest first; content sweeps are retained-size capped.
DISCOVERY_CACHE_MAX_ENTRIES = 256
DISCOVERY_CACHE_MAX_CONTENT_BYTES = 16_777_216
_DISCOVERY_CACHE: OrderedDict[
    tuple[pathlib.Path, str, bool],
    tuple[tuple[pathlib.Path, ...] | Mapping[pathlib.Path, str], int],
] = OrderedDict()
_DISCOVERY_CACHE_BYTES = 0
_DISCOVERY_CACHE_LOCK = threading.Lock()


def _git_pathspec(pattern: str) -> str:
    """Translate a slashless discovery pattern to a git glob matching at any depth."""
    if "/" in pattern:
        return pattern
    return f":(glob)**/{pattern}"


def _discovered_files(
    root: pathlib.Path, pattern: str, *, content: bool
) -> tuple[pathlib.Path, ...] | Mapping[pathlib.Path, str]:
    """Bounded memo body behind the overloads; only ``clear_discovery_cache`` empties it.
    Content selections are read-only mappings charged at retained object size."""
    global _DISCOVERY_CACHE_BYTES
    key = (root, pattern, content)
    with _DISCOVERY_CACHE_LOCK:
        cached = _DISCOVERY_CACHE.get(key)
        if cached is not None:
            _DISCOVERY_CACHE.move_to_end(key)
            return cached[0]
    keep = _matching_files_on_disk(root, pattern)
    if not (root / ".git").exists():
        selected = tuple(sorted(keep))
    else:
        listed = run_git("ls-files", _git_pathspec(pattern), root=root)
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
    if content:
        # Content sweeps survive undecodable bytes: the read door replaces them.
        content_result: Mapping[pathlib.Path, str] = MappingProxyType(
            {path: read_file_text(path, errors="replace") for path in selected}
        )
        result: tuple[pathlib.Path, ...] | Mapping[pathlib.Path, str] = content_result
        cost = sum(sys.getsizeof(text) for text in content_result.values())
    else:
        result = selected
        cost = 0
    if cost > DISCOVERY_CACHE_MAX_CONTENT_BYTES:
        return result
    with _DISCOVERY_CACHE_LOCK:
        existing = _DISCOVERY_CACHE.get(key)
        if existing is not None:
            _DISCOVERY_CACHE.move_to_end(key)
            return existing[0]
        _DISCOVERY_CACHE[key] = (result, cost)
        _DISCOVERY_CACHE_BYTES += cost
        while (
            len(_DISCOVERY_CACHE) > DISCOVERY_CACHE_MAX_ENTRIES
            or _DISCOVERY_CACHE_BYTES > DISCOVERY_CACHE_MAX_CONTENT_BYTES
        ):
            _, (_, evicted_cost) = _DISCOVERY_CACHE.popitem(last=False)
            _DISCOVERY_CACHE_BYTES -= evicted_cost
    return result


def read_file_text(path: pathlib.Path, *, errors: str = "strict") -> str:
    """Read a file's text through the sanctioned door (scripts.walk_primitives).

    A sweep that must survive one undecodable byte passes ``errors="replace"``
    and says so at the call site; the default stays loud.
    """
    return path.read_text(encoding="utf-8", errors=errors)


def read_head_text(path: pathlib.Path, limit: int, *, errors: str = "replace") -> str:
    """Read at most ``limit`` bytes from the head of a file, through this same door.

    A head-line scan is bounded work: reading a whole corpus to keep five lines of each
    file cost 14.6 MB of bytes read per hook run, so the read itself is bounded here.
    """
    with path.open("rb") as handle:
        return handle.read(limit).decode("utf-8", errors=errors)


# One canonical AST per (path, source digest); keyed on content, never (mtime, size).
# Rewrite preserving size/mtime re-parses from fresh bytes. Bounded LRU: oldest out.
PARSE_CACHE_MAX_ENTRIES = 1536


# Typed parse metadata record: (source_sha256, ast_schema_version).
type _ParseCacheMetadata = tuple[str, str]

_PARSE_CACHE: OrderedDict[tuple[str, str], tuple[ast.Module, _ParseCacheMetadata]] = OrderedDict()
# Weak path-to-live-tree index within this module: warm walks retain no AST beside
# _PARSE_CACHE; suite lru caches are bounded by their registered scoped reset.
_TREES_BY_PATH: weakref.WeakValueDictionary[pathlib.Path, ast.Module] = weakref.WeakValueDictionary()

# AST schema version - increment when AST structure expectations change
_AST_SCHEMA_VERSION = "3.12"


def parsed_source(source: str, filename: str = "<module>") -> ast.Module:
    """The single parse entry for source strings, including synthetic gate probes."""
    return ast.parse(source, filename=filename)


def _parse_cache_key(path: pathlib.Path, source_sha256: str) -> tuple[str, str]:
    """The parse-cache key for one path and source digest."""
    return (str(path), source_sha256)


def _store_parse_entry(key: tuple[str, str], entry: tuple[ast.Module, _ParseCacheMetadata]) -> None:
    """Insert one parse entry and evict the oldest past the cache bound."""
    _PARSE_CACHE[key] = entry
    while len(_PARSE_CACHE) > PARSE_CACHE_MAX_ENTRIES:
        _PARSE_CACHE.popitem(last=False)


def _tree_parse_metadata(tree: ast.Module) -> _ParseCacheMetadata:
    """The typed parse metadata record attached by the canonical parse door."""
    return object.__getattribute__(tree, "_parse_cache_metadata")


def _canonical_from_source(path: pathlib.Path, source: str) -> tuple[ast.Module, _ParseCacheMetadata]:
    """Parse once per (path, digest); metadata lives on the canonical tree."""
    source_sha256 = hashlib.sha256(source.encode()).hexdigest()
    key = _parse_cache_key(path, source_sha256)
    cached = _PARSE_CACHE.get(key)
    if cached is not None:
        _PARSE_CACHE.move_to_end(key)
        return cached
    tree = parsed_source(source, str(path))
    metadata: _ParseCacheMetadata = (source_sha256, _AST_SCHEMA_VERSION)
    object.__setattr__(
        tree,
        "_cache_metadata",
        {"source_sha256": source_sha256, "ast_schema_version": _AST_SCHEMA_VERSION},
    )
    object.__setattr__(tree, "_parse_cache_metadata", metadata)
    entry = (tree, metadata)
    _store_parse_entry(key, entry)
    return entry


def _canonical_pair(path: pathlib.Path) -> tuple[ast.Module, _ParseCacheMetadata]:
    """Parse once per (path, digest); metadata lives on the canonical tree."""
    if not path.is_file():
        raise FileNotFoundError(f"ast requested for a nonexistent source file: {path}")
    return _canonical_from_source(path, path.read_text(encoding="utf-8"))


def canonical_tree(path: pathlib.Path) -> ast.Module:
    """The one shared read-only AST for `path`; callers must not mutate it."""
    tree = _canonical_pair(path)[0]
    _TREES_BY_PATH[path] = tree
    return tree


def canonical_tree_from_source(path: pathlib.Path, source: str) -> ast.Module:
    """The shared AST for committed source at `path`, through the canonical cache."""
    return _canonical_from_source(path, source)[0]


def _parsed_copy(path: pathlib.Path) -> ast.Module:
    """Private copy door for mutation-boundary tests; readers use canonical_tree."""
    return copy.deepcopy(canonical_tree(path))


def tree_paths_under(directory: pathlib.Path) -> tuple[pathlib.Path, ...]:
    """Every module path under ``directory``, walking only -- no parse."""
    if directory.is_file():
        return (directory,)
    return tuple(sorted(directory.rglob("*.py")))


def trees_under(directory: pathlib.Path) -> tuple[tuple[pathlib.Path, ast.Module], ...]:
    """``(path, tree)`` for every module under ``directory``; paths walked once.

    Warm calls reuse live weak-indexed trees until ``clear_tree_cache`` (content or
    path changes need that reset); this module retains no AST beyond the parse cache."""
    return tuple((path, _warm_tree(path)) for path in _tree_paths_under(directory))


def _warm_tree(path: pathlib.Path) -> ast.Module:
    """The live canonical tree for ``path`` without a read, else a fresh read-backed tree."""
    live = _TREES_BY_PATH.get(path)
    if live is not None:
        metadata = _tree_parse_metadata(live)
        source_sha256, _schema_version = metadata
        key = _parse_cache_key(path, source_sha256)
        if key in _PARSE_CACHE:
            _PARSE_CACHE.move_to_end(key)
        else:
            _store_parse_entry(key, (live, metadata))
        return live
    return canonical_tree(path)


@lru_cache(maxsize=64)
def _tree_paths_under(directory: pathlib.Path) -> tuple[pathlib.Path, ...]:
    """Cached path walk under ``directory``; holds only paths, never parsed trees."""
    return tree_paths_under(directory)


def clear_tree_cache() -> None:
    """Drop the path-walk memo, live-tree index and parse cache together."""
    _tree_paths_under.cache_clear()
    _TREES_BY_PATH.clear()
    _PARSE_CACHE.clear()
