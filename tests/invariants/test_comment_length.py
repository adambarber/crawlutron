"""A comment block longer than two lines is documentation wearing a comment.

Inline comments carry line-local WHY; a third line substitutes for a docstring.
The count is a budget ratchet, fed by one scan, that only moves down.
"""

from __future__ import annotations

import ast
import pathlib
import re
from collections.abc import Callable

import pytest

from scripts.extract_comments import over_line_docstrings
from tests._walk_primitives import SCAN_ROOTS, canonical_tree, declared_root_files, discovered_files
from tests.chokepoint_paths import REPO_ROOT

#: The most consecutive full-line ``#`` comments a block may run.
LIMIT = 2

#: This module's own import path, so a monkeypatch target cannot drift from the file it names.
TARGET = "tests.invariants.test_comment_length"

#: Compile-time, runtime and test docstrings may run no longer than three lines.
DOC_LIMIT = 3


#: A block's last line may not stop mid-clause: connectives, trailing commas and dangling dashes are a cut
#: clause. A trailing run of 3+ dashes is a banner, kept.
_DANGLING_END = re.compile(
    r"(,|(?<!-)--| (and|or|but|so|which|that|the|a|an|of|to|with|without|"
    r"not|as|by|for|from|in|into|on|at|per|than|then|when|while|because|"
    r"unless|until|where|whether|is|are|was|were|be|been|if|it|its|their|"
    r"our|your|no|each|every|either|neither|both|all|some|any|most|more|"
    r"less|other|another|such|via|using))$"
)

#: A line whose whole tail is a dash run is a divider or banner, never a clause.
_DECORATIVE_TAIL = re.compile(r"-{3,}\s*$")


def comment_blocks(source: str) -> list[tuple[int, int, int, str]]:
    """Every blank-joined comment block as ``(start, end, lines, last_text)``.

    One scan feeds both detectors; the two metrics differ only in which block
    row they test, so the line count and last line travel with the block.
    """
    blocks: list[tuple[int, int, int, str]] = []
    count = 0
    first = last = 0
    last_text = ""
    for lineno, line in enumerate(source.splitlines(), start=1):
        stripped = line.strip()
        if stripped.startswith("#"):
            count += 1
            if count == 1:
                first = lineno
            last = lineno
            last_text = stripped
        elif not stripped:
            continue  # a blank line does not end a comment block
        else:
            if count:
                blocks.append((first, last, count, last_text))
            count = 0
    if count:
        blocks.append((first, last, count, last_text))
    return blocks


def long_comment_runs(source: str) -> list[tuple[int, int]]:
    """Every blank-joined comment block of more than ``LIMIT`` comment lines."""
    return [(start, end) for start, end, count, _ in comment_blocks(source) if count > LIMIT]


def dangling_comment_blocks(source: str) -> list[tuple[int, int, str]]:
    """Blocks whose last line stops mid-clause, with the offending line."""
    return [
        (start, end, text)
        for start, end, _count, text in comment_blocks(source)
        if _DANGLING_END.search(text) and not _DECORATIVE_TAIL.search(text)
    ]


#: A shell script is selected by suffix or shebang, never by a name list the tree can leave behind.
_SHELL_INTERPRETERS = frozenset({"sh", "bash", "dash", "zsh", "ksh"})


def _interpreter_is_a_shell(source: str) -> bool:
    """Whether the shebang's interpreter (optional ``env``, options skipped) names a shell."""
    first = source.splitlines()[:1]
    if not first or not first[0].startswith("#!"):
        return False
    words = first[0][2:].split()
    if words and pathlib.PurePath(words[0]).name == "env":
        words = [word for word in words[1:] if not word.startswith("-")]
    return bool(words) and pathlib.PurePath(words[0]).name in _SHELL_INTERPRETERS


def shell_scripts() -> tuple[pathlib.Path, ...]:
    """Every tracked shell script at any depth under scripts/, suffixed or shebang-named.

    The surface is the tree, not a tuple: a new .sh file -- nested or not -- joins the sweep the
    moment git tracks it, so the gate can no longer go blind because nobody extended a list.
    """
    tracked = discovered_files(REPO_ROOT, "scripts/**", include_content=True)
    found = tuple(
        path
        for path, source in sorted(tracked.items())
        if path.suffix == ".sh" or _interpreter_is_a_shell(source)
    )
    if not found:
        raise AssertionError(
            f"no shell scripts discovered under {REPO_ROOT / 'scripts'}: the sweep would be vacuous"
        )
    return found


def _swept_files(root: str) -> tuple[pathlib.Path, ...]:
    """The files one root's source sweep reads: its .py modules plus, for scripts/, every shell script."""
    files = list(declared_root_files(root))
    if root == "scripts":
        files.extend(shell_scripts())
    return tuple(files)


def _root_findings[T](root: str, collect: Callable[[str], list[T]]) -> dict[str, list[T]]:
    """Every ``collect`` hit under one root, as ``{file: [findings]}``; tree readers use
    ``_root_tree_findings``. ``collect`` gets the file's source, shell scripts included in scripts/.
    """
    found: dict[str, list[T]] = {}
    for path in _swept_files(root):
        findings = collect(path.read_text(encoding="utf-8"))
        if findings:
            found[path.relative_to(REPO_ROOT).as_posix()] = findings
    return found


def _root_tree_findings[T](
    root: str, collect: Callable[[ast.Module, pathlib.Path], list[T]]
) -> dict[str, list[T]]:
    """:func:`_root_findings` for a tree-taking ``collect``: the session parse cache
    serves every reader, so the docstring gates stop re-parsing each file."""
    found: dict[str, list[T]] = {}
    for path in declared_root_files(root):
        findings = collect(canonical_tree(path), path)
        if findings:
            found[path.relative_to(REPO_ROOT).as_posix()] = findings
    return found


def demoted_docstrings(tree: ast.Module) -> list[tuple[int, int, str]]:
    """Every docstring that sits below the first statement, so it documents nothing.

    A string expression is a docstring only when it is the first statement;
    below an annotation it is a dead string the object does not carry.
    """
    found: list[tuple[int, int, str]] = []
    for node in ast.walk(tree):
        if not isinstance(node, (ast.ClassDef, ast.FunctionDef, ast.AsyncFunctionDef)):
            continue
        if ast.get_docstring(node) is not None:
            continue
        for statement in node.body:
            if not isinstance(statement, ast.Expr):
                continue
            if isinstance(statement.value, ast.Constant) and isinstance(statement.value.value, str):
                found.append((statement.lineno, statement.end_lineno or statement.lineno, node.name))
                break
    return found


def _root_all_blocks(root: str) -> dict[str, list[tuple[int, int, str]]]:
    """Every dangling block under one root, as ``{file: [(start, end, text)]}``."""
    return _root_findings(root, dangling_comment_blocks)


def _planted_module(tmp_path: pathlib.Path, name: str, source: str) -> pathlib.Path:
    """One file under a temporary ``scripts/`` root, written with ``source``."""
    path = tmp_path / "scripts" / name
    path.parent.mkdir(exist_ok=True)
    path.write_text(source, encoding="utf-8")
    return path


def _planted_offenders(
    tmp_path: pathlib.Path,
    monkeypatch: pytest.MonkeyPatch,
    *,
    modules: tuple[pathlib.Path, ...] = (),
    shells: tuple[pathlib.Path, ...] = (),
) -> list[str]:
    """The enforcement sweep's messages over one planted ``scripts/`` root, nothing else read."""
    monkeypatch.setattr(f"{TARGET}.REPO_ROOT", tmp_path)
    monkeypatch.setattr(f"{TARGET}.declared_root_files", lambda _root: modules)
    monkeypatch.setattr(f"{TARGET}.shell_scripts", lambda: shells)
    monkeypatch.setattr(f"{TARGET}.SCAN_ROOTS", ("scripts",))
    return [_format_long_comment_run(name, item) for name, item in _zero_everywhere(long_comment_runs)]


def test_every_tracked_shell_script_is_inside_the_comment_budget_surface() -> None:
    """The tree decides the surface: every tracked shell script is swept, extensionless doors too.

    The banner used to survive because scripts/ sat outside the comment-budget surface and a
    bash script has no ``.py`` suffix for the glob to pick up.
    """
    derived = shell_scripts()
    assert any(not path.suffix for path in derived), "scripts/gate must be derived by its shebang"
    assert set(derived) <= set(_swept_files("scripts"))
    for path in derived:
        planted = path.read_text(encoding="utf-8") + "\n# one\n# two\n# three\n"
        assert long_comment_runs(planted), f"{path.name}: the detector must fire on a planted run"
    # The shebang counts toward a run, so a helper banner is never free.
    assert long_comment_runs("#!/bin/sh\n# one\n# two\n# three\n") == [(1, 4)]


def test_a_nested_shell_script_joins_the_sweep(
    tmp_path: pathlib.Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A script one directory down is swept: the shallow filter used to drop it while git listed it."""
    nested = tmp_path / "scripts" / "tools" / "nested.sh"
    nested.parent.mkdir(parents=True)
    nested.write_text("#!/bin/sh\necho nested\n", encoding="utf-8")
    (tmp_path / "scripts" / "gate").write_text("#!/bin/sh\n", encoding="utf-8")
    monkeypatch.setattr(f"{TARGET}.REPO_ROOT", tmp_path)
    derived = [path.relative_to(tmp_path).as_posix() for path in shell_scripts()]
    assert derived == ["scripts/gate", "scripts/tools/nested.sh"]


def test_the_shell_widening_never_narrows_the_python_sweep(
    tmp_path: pathlib.Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A planted .py run still reds through the same sweep; shell files only ever add."""
    module = _planted_module(tmp_path, "planted.py", "x = 1\n# one\n# two\n# three\n")
    offenders = _planted_offenders(tmp_path, monkeypatch, modules=(module,))
    assert offenders == ["scripts/planted.py:2: comment run exceeds the 2-line limit"]


def test_a_planted_shell_run_reaches_the_enforcement_sweep(
    tmp_path: pathlib.Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A long run in a shell script reds the file:line enforcement, not just a membership check."""
    script = _planted_module(tmp_path, "planted.sh", "#!/bin/sh\n# one\n# two\n# three\n")
    offenders = _planted_offenders(tmp_path, monkeypatch, shells=(script,))
    assert offenders == ["scripts/planted.sh:1: comment run exceeds the 2-line limit"]


@pytest.mark.parametrize(
    ("shebang", "is_shell"),
    [
        ("#!/bin/sh", True),
        ("#!/usr/bin/env bash", True),
        ("#!/usr/bin/env -S bash -e", True),
        ("#! /bin/zsh -e", True),
        ("#!/usr/bin/env python3", False),
        ("#!/usr/bin/env node", False),
        ("#!/usr/bin/env", False),
        ("#!/bin/csh", False),
        ("# not a shebang", False),
        ("", False),
    ],
)
def test_a_shebang_is_classified_by_its_interpreter(shebang: str, is_shell: bool) -> None:
    """Only shell interpreters count: no shebang, a bare ``env`` and env options must not fool it."""
    assert _interpreter_is_a_shell(f"{shebang}\necho body\n") is is_shell


def test_a_vacuous_shell_sweep_is_refused(monkeypatch: pytest.MonkeyPatch) -> None:
    """A derivation that finds nothing is an error, never a silent empty sweep."""
    monkeypatch.setattr(f"{TARGET}.discovered_files", lambda *_args, **_kwargs: {})
    with pytest.raises(AssertionError, match="the sweep would be vacuous"):
        shell_scripts()


def test_only_shell_scripts_join_the_set(tmp_path: pathlib.Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """A python-shebang script and a text file stay out; a .sh and an env-bash door join."""
    files = {
        tmp_path / "scripts" / "tool": "#!/usr/bin/env python3\n",
        tmp_path / "scripts" / "notes.txt": "plain text\n",
        tmp_path / "scripts" / "run.sh": "#!/bin/sh\n",
        tmp_path / "scripts" / "gate": "#!/usr/bin/env bash\nset -eu\n",
    }
    monkeypatch.setattr(f"{TARGET}.REPO_ROOT", tmp_path)
    monkeypatch.setattr(f"{TARGET}.discovered_files", lambda *_args, **_kwargs: files)
    assert [path.name for path in shell_scripts()] == ["gate", "run.sh"]


def test_only_the_scripts_root_gains_shell_files(monkeypatch: pytest.MonkeyPatch) -> None:
    """Every other root's sweep is unchanged: shell files only ever add under scripts/."""
    script = REPO_ROOT / "scripts" / "run.sh"
    monkeypatch.setattr(f"{TARGET}.shell_scripts", lambda: (script,))
    assert _swept_files("scripts") == (*declared_root_files("scripts"), script)
    assert _swept_files("tests") == declared_root_files("tests")


def test_blank_lines_do_not_split_a_block() -> None:
    """A block chopped by blank lines is still one block -- the split is a
    cheat this gate exists to catch, not a formatting choice it blesses."""
    assert long_comment_runs("# one\n\n# two\n# three\n") == [(1, 4)]
    assert long_comment_runs("# one\n# two\n\n# three\n# four\n\n# five\n") == [(1, 7)]


def test_a_block_cut_mid_clause_fires() -> None:
    """The dangling-end detector bites on a cut clause, and only on that."""
    assert dangling_comment_blocks("# the cap is a fleet ceiling, and\nx = 1\n") == [
        (1, 1, "# the cap is a fleet ceiling, and")
    ]
    assert dangling_comment_blocks("# so the budget is\n# charged in the\nx = 1\n") == [
        (1, 2, "# charged in the")
    ]
    assert dangling_comment_blocks("# The cap is a fleet ceiling.\nx = 1\n") == []
    assert dangling_comment_blocks("# done: a table constraint follows\nx = 1\n") == []
    assert dangling_comment_blocks("# --- Structured discovery ---\nx = 1\n") == []


def _zero_everywhere[T](collect: Callable[[str], list[T]]) -> list[tuple[str, T]]:
    """Every finding of ``collect`` across the derived scan surface, with file and raw item."""
    offenders: list[tuple[str, T]] = []
    for root in SCAN_ROOTS:
        for name, items in _root_findings(root, collect).items():
            for item in items:
                offenders.append((name, item))
    return offenders


def _format_long_comment_run(name: str, item: tuple[int, int]) -> str:
    return f"{name}:{item[0]}: comment run exceeds the 2-line limit"


def _format_overlong_docstring(name: str, item: tuple[int, int, str]) -> str:
    lineno, _end, kind = item
    return f"{name}:{lineno}: {kind} exceeds the 3-line docstring limit"


def test_zero_long_comment_runs_everywhere() -> None:
    """Zero long comment runs in crawlutron/, tests/ and scripts/ -- no budget, no exemption."""
    offenders = [_format_long_comment_run(name, item) for name, item in _zero_everywhere(long_comment_runs)]
    assert not offenders, "\n".join(offenders)


def test_no_overlong_docstring_anywhere() -> None:
    """Zero over-limit docstrings across SCAN_ROOTS -- no budget, no exemption."""
    offenders: list[str] = []
    for root in SCAN_ROOTS:
        for name, items in _root_tree_findings(
            root, lambda tree, _p: over_line_docstrings(tree, DOC_LIMIT)
        ).items():
            for item in items:
                offenders.append(_format_overlong_docstring(name, item))
    assert not offenders, "\n".join(offenders)


def test_no_docstring_sits_below_the_first_statement() -> None:
    """A docstring below the first statement documents nothing.

    The length gate could not see this: the string was a statement, so it had
    a length, and the object it claimed to document carried no documentation.
    """
    failures: list[str] = []
    for root in SCAN_ROOTS:
        for name, items in _root_tree_findings(root, lambda tree, _p: demoted_docstrings(tree)).items():
            for lineno, _end, symbol in items:
                failures.append(f"{name}:{lineno}: {symbol} has a docstring that documents nothing")
    assert not failures, "\n".join(failures)


def test_no_comment_block_ends_mid_clause() -> None:
    """Every block in the tree closes the thought it opens."""
    offenders: list[str] = []
    for root in SCAN_ROOTS:
        for name, found in _root_all_blocks(root).items():
            for start, _end, text in found:
                offenders.append(f"{name}:{start}: comment block ends mid-clause ({text})")
    assert not offenders, (
        "a comment block closes mid-clause; finish the thought or split the block -- "
        "the rule is that every block ends on a complete clause, not a dangling "
        "connective or comma:\n" + "\n".join(offenders)
    )


def _planted_gate_red(
    tmp_path: pathlib.Path, monkeypatch: pytest.MonkeyPatch, source: str, gate: Callable[[], None]
) -> str:
    """The message the real enforcement gate raises over one planted ``scripts/`` file."""
    path = _planted_module(tmp_path, "planted.py", source)
    monkeypatch.setattr(f"{TARGET}.REPO_ROOT", tmp_path)
    monkeypatch.setattr(f"{TARGET}.declared_root_files", lambda _root: (path,))
    monkeypatch.setattr(f"{TARGET}.shell_scripts", lambda: ())
    monkeypatch.setattr(f"{TARGET}.SCAN_ROOTS", ("scripts",))
    with pytest.raises(AssertionError) as raised:
        gate()
    return str(raised.value)


def test_the_docstring_gate_names_a_planted_violation(
    tmp_path: pathlib.Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Enforcement, not shape: the real gate reds on a 4-line docstring and names file, line and symbol."""
    message = _planted_gate_red(
        tmp_path,
        monkeypatch,
        'def f():\n    """one\n    two\n    three\n    four\n    """\n',
        test_no_overlong_docstring_anywhere,
    )
    assert "scripts/planted.py:2: f exceeds the 3-line docstring limit" in message


def test_the_demoted_docstring_gate_names_a_planted_violation(
    tmp_path: pathlib.Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A docstring below the first statement reds the real gate naming the symbol it documents nothing."""
    message = _planted_gate_red(
        tmp_path,
        monkeypatch,
        'def f():\n    x = 1\n    """doc"""\n',
        test_no_docstring_sits_below_the_first_statement,
    )
    assert "scripts/planted.py:3: f has a docstring that documents nothing" in message


def test_the_mid_clause_gate_names_a_planted_violation(
    tmp_path: pathlib.Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A block ending on a connective reds the real gate naming the block and its text."""
    message = _planted_gate_red(
        tmp_path,
        monkeypatch,
        "x = 1\n# the cap is a fleet ceiling, and\ny = 2\n",
        test_no_comment_block_ends_mid_clause,
    )
    assert (
        "scripts/planted.py:2: comment block ends mid-clause (# the cap is a fleet ceiling, and)" in message
    )


def test_declared_scan_roots_fail_loud_when_vacuous(
    tmp_path: pathlib.Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A gate iterating a missing or file-less root is SILENTLY vacuous: the package rename left this gate
    scanning app/ for months. Both seams fail loud -- the walk entry refuses a root resolving to nothing,
    the AST loader refuses a nonexistent file.
    """
    import tests._walk_primitives as walk

    monkeypatch.setattr(walk, "REPO_ROOT", tmp_path)
    (tmp_path / "exists").mkdir()
    (tmp_path / "exists" / "real.py").write_text("x = 1\n")
    (tmp_path / "hollow").mkdir()

    # Walk-entry seam: missing root, hollow root, and the real file resolves.
    with pytest.raises(AssertionError, match="declared scan root does not exist: absent/"):
        walk.declared_root_files("absent")
    with pytest.raises(AssertionError, match="declared scan root contains no .py files: hollow/"):
        walk.declared_root_files("hollow")
    assert [p.name for p in walk.declared_root_files("exists")] == ["real.py"]

    # AST-ask seam: canonical_tree() blows up at the ask for a nonexistent file.
    with pytest.raises(FileNotFoundError, match="nonexistent source file"):
        walk.canonical_tree(tmp_path / "absent" / "ghost.py")
