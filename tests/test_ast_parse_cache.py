"""S6 contract: _parsed_copy() shares one canonical AST per (path, content) per session and returns
isolated copies with metadata. Re-parses on any content change -- even a rewrite that keeps
size and mtime identical (the same-size-same-mtime stale hole).
"""

import ast
import builtins
import os
from collections.abc import Callable

from tests._walk_primitives import _parsed_copy, canonical_tree
from tests.invariants._clock_family import single_target_assigns

#: One intercepted ``builtins.compile`` call: source type and filename.
_CompileCall = tuple[str, str]


def _recording_compile(recorded: list[_CompileCall], real: Callable[..., object]) -> Callable[..., object]:
    """Wrap ``builtins.compile`` so every call that is not an ``ast.parse`` is recorded.

    The discriminator is ``PyCF_ONLY_AST`` (what ``ast.parse`` passes), never the source
    type: skipping ``str`` is what made a hand-written compile inside the door invisible.
    """

    def recording(
        source: object,
        filename: str = "<unknown>",
        mode: str = "exec",
        flags: int = 0,
        *args,
        **kwargs,
    ):
        if not flags & ast.PyCF_ONLY_AST:
            recorded.append((type(source).__name__, str(filename)))
        return real(source, filename, mode, flags, *args, **kwargs)

    return recording


def _assigned_constant(tree: ast.Module, name: str) -> object:
    """The value of the first top-level literal assignment to `name`."""
    for target, node in single_target_assigns(tree):
        if target == name and isinstance(node.value, ast.Constant):
            return node.value.value
    raise AssertionError(f"no literal assignment to {name} in _parsed_copy tree")


def test_parsed_returns_isolated_copies_with_identical_metadata_and_structure(tmp_path) -> None:
    """Repeat reads of unchanged content yield isolated copies with identical
    cache metadata and structural equality (ast.dump). Object identity is NOT
    guaranteed -- each caller receives an independent copy.
    """
    path = tmp_path / "share.py"
    path.write_text("SHARED = 1\n", encoding="utf-8")
    tree1 = _parsed_copy(path)
    tree2 = _parsed_copy(path)
    # Must be different objects (isolated copies)
    assert tree1 is not tree2, "_parsed_copy() must return isolated copies, not shared object"
    # Both must carry cache metadata
    assert hasattr(tree1, "_cache_metadata"), "tree1 missing _cache_metadata"
    assert hasattr(tree2, "_cache_metadata"), "tree2 missing _cache_metadata"
    # Metadata must be identical (same canonical source)
    assert tree1._cache_metadata == tree2._cache_metadata, "metadata mismatch for same source"
    # Structural equality via ast.dump
    assert ast.dump(tree1) == ast.dump(tree2), "copies must be structurally identical"


def test_canonical_tree_is_shared_while_parsed_still_copies(tmp_path) -> None:
    """Readers share the canonical tree; mutation tests still get copies."""
    path = tmp_path / "shared.py"
    path.write_text("SHARED = 1\n", encoding="utf-8")
    first = canonical_tree(path)
    assert canonical_tree(path) is first
    metadata = getattr(first, "_cache_metadata", None)
    assert isinstance(metadata, dict) and metadata["source_sha256"]
    copy = _parsed_copy(path)
    assert copy is not first
    assert ast.dump(copy) == ast.dump(first)


def test_same_size_same_mtime_rewrite_is_reparsed(tmp_path) -> None:
    """A rewrite preserving both size and mtime is still re-_parsed_copy from fresh source.

    Keying on (mtime_ns, size) cannot identify content; keying on the content digest can.
    """
    path = tmp_path / "rewrite.py"
    path.write_text("BODY = 10\n", encoding="utf-8")  # ten bytes
    stamp = path.stat()
    assert _assigned_constant(_parsed_copy(path), "BODY") == 10

    path.write_text("BODY = 20\n", encoding="utf-8")  # still ten bytes
    os.utime(path, ns=(stamp.st_atime_ns, stamp.st_mtime_ns))
    assert path.stat().st_size == stamp.st_size
    assert path.stat().st_mtime_ns == stamp.st_mtime_ns

    value = _assigned_constant(_parsed_copy(path), "BODY")
    assert value == 20, f"stale source served after same-size-same-mtime rewrite: got {value}"


def test_a_fresh_parse_neither_compiles_nor_relocates_the_tree(tmp_path, monkeypatch) -> None:
    """A parse is a parse: no compiling, no location repair.

    `ast.parse` already returns a fully-located, compilable module; a real ``compile``
    in the door would be work doing itself over.
    """
    path = tmp_path / "compile_free.py"
    path.write_text("COMPILED = 1\n", encoding="utf-8")
    compiled: list[_CompileCall] = []
    relocated: list[object] = []
    real_fix = ast.fix_missing_locations

    def counting_fix(tree):
        relocated.append(tree)
        return real_fix(tree)

    monkeypatch.setattr(builtins, "compile", _recording_compile(compiled, builtins.compile))
    monkeypatch.setattr(ast, "fix_missing_locations", counting_fix)
    canonical_tree(path)

    assert compiled == [], f"parsing compiled {len(compiled)} source(s) outside ast.parse: {compiled}"
    assert relocated == [], (
        f"parsing relocated {len(relocated)} tree(s); ast.parse already sets every location"
    )


def test_the_compile_recorder_distinguishes_a_real_compile_from_ast_parse(monkeypatch) -> None:
    """A str source compiled for real must count; ``ast.parse``'s own compile must not.

    Skipping ``str`` sources made a ``compile(text, "<s>", "exec")`` inside the parse
    door invisible; the flag, not the source type, tells the two apart.
    """
    compiled: list[_CompileCall] = []
    monkeypatch.setattr(builtins, "compile", _recording_compile(compiled, builtins.compile))

    compile("X = 1", "<plain-str>", "exec")
    compile(b"X = 1", "<plain-bytes>", "exec")
    assert compiled == [("str", "<plain-str>"), ("bytes", "<plain-bytes>")], compiled

    compiled.clear()
    ast.parse("X = 1", "<parsed>")
    assert compiled == [], "ast.parse's own AST-only compile must not count as a compile"


def test_parsed_copies_are_mutation_isolated(tmp_path) -> None:
    """Mutating one caller's copy must not affect another caller's copy."""
    path = tmp_path / "mutate.py"
    path.write_text("X = 1\nY = 2\n", encoding="utf-8")
    tree1 = _parsed_copy(path)
    tree2 = _parsed_copy(path)
    initial_dump2 = ast.dump(tree2)
    # Mutate tree1
    bogus_node = ast.Expr(value=ast.Constant(value="MUTATED", lineno=99999))
    tree1.body.append(bogus_node)
    # tree2 must be unchanged
    assert ast.dump(tree2) == initial_dump2, "tree2 was corrupted by tree1's mutation"
    # tree1 must show the mutation
    assert ast.dump(tree1) != initial_dump2, "tree1 mutation not reflected"
