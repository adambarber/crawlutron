"""Documents point at paths that exist; manifests set no dead knob."""

from __future__ import annotations

import ast
import pathlib
import re
import tempfile

import pytest

from scripts.git_files import run_git, tracked_paths
from tests._workflow_documents import (
    _DOC_REFERENCE_EXCLUSIONS,
    _live_documents,
    _markdown_documents,
)
from tests.chokepoint_paths import REPO_ROOT
from tests.chokepoint_walks import canonical_tree, discovered_files
from tests.invariants._doc_json_examples import _doc_example_offenders
from tests.invariants._env_knobs import _KNOB_PATTERN, _consumed_knobs
from tests.rules import Direct, Rule

_BACKTICKED_PATH = re.compile(
    # A directory must carry its trailing slash: an optional one would let bare prose such as ``and/or`` read
    # as a path claim, and a gate that reports noise gets disabled rather than obeyed.
    r"^[\w][\w./-]*/(?:[\w./-]*\.(?:py|md|toml|json|ya?ml|ini|cfg|txt|in|sh)(?::[\w.-]+)?)?$"
)


_BACKTICKED_REPO_DOCUMENT = re.compile(r"^[\w][\w-]*\.md$")


def _is_tree_path_claim(candidate: str) -> bool:
    """Whether a backticked span claims something exists in this repository.

    A slash claims the tree; a bare basename does not; bare ``.md`` is the exception
    (a renamed-document hole). A dot-prefixed span (``.venv/``) is a named known gap."""
    return bool(_BACKTICKED_PATH.match(candidate) or _BACKTICKED_REPO_DOCUMENT.match(candidate))


def _claim_is_tracked(path: str, tracked: set[str]) -> bool:
    """Whether a claim names a tracked file, or a directory holding at least one."""
    if path.endswith("/"):
        return any(name.startswith(path) for name in tracked)
    return path in tracked


def _broken_doc_reference_offenders(
    root: pathlib.Path = REPO_ROOT, documents: list[str] | None = None
) -> list[str]:
    """Every repo path a live document tells a reader to open must be git-tracked.

    Records of what was true legitimately cite deleted files -- exempted BY
    NAME. The params enable a copy bite against a real scratch repository."""
    tracked = set(tracked_paths(root))
    if not tracked:
        # An empty oracle would report every claim broken; say the oracle failed instead.
        return [f"git tracks nothing under {root}, so no path claim can be checked"]
    offenders: list[str] = []
    contents = discovered_files(root, "*.md", include_content=True)
    for name in _live_documents() if documents is None else documents:
        document = root / name
        for span in re.findall(r"`([^`\n]+)`", contents[document]):
            candidate = span.strip()
            if not candidate:
                # Double backticks (``word``) leave whitespace captures.
                continue
            if not _is_tree_path_claim(candidate):
                continue
            path = candidate.split(":")[0]
            if not _claim_is_tracked(path, tracked):
                offenders.append(f"{name} points at `{candidate}`, which git does not track")
    return offenders


_DOTTED_APP_SYMBOL = re.compile(r"^(?:crawlutron|safe_url)[\w./]+$")
_FILE_EXTENSIONS = frozenset(
    {".py", ".md", ".toml", ".json", ".yaml", ".yml", ".ini", ".cfg", ".txt", ".in", ".sh"}
)


def _is_app_symbol_reference(candidate: str) -> bool:
    """Whether a backticked token is a crawlutron module.symbol reference (not a file path)."""
    if not _DOTTED_APP_SYMBOL.match(candidate):
        return False
    if candidate.endswith("/"):
        return False
    last_segment = candidate.split("/")[-1]
    # A real file reference ends with a known source/doc extension; a symbol
    # reference (crawlutron/logging_config.configure_service_logging) does not.
    if any(last_segment.endswith(ext) for ext in _FILE_EXTENSIONS):
        return False
    return True


_BARE_IDENT = re.compile(r"^[_A-Za-z][\w]*$")

# Bare words used as prose, shell commands, or feature option keys -- never app symbols.
_NON_SYMBOL_WORDS = frozenset(
    {
        "git",
        "python3",
        "pip",
        "python",
        "docker",
        "curl",
        "bash",
        "sh",
        "make",
        "npm",
        "node",
        "main",
        "run",
        "test",
        "build",
        "clone",
        "enter",
        "source",
        "activate",
        "checkout",
        "branch",
        "merge",
        "commit",
        "push",
        "pull",
        "note",
        "code",
        "field",
        "value",
        "type",
        "port",
        "host",
        "http",
        "https",
        "venv",
        "PEP",
        "True",
        "False",
        "None",
        # Python keywords that look like identifiers but are never app symbols.
        "and",
        "as",
        "assert",
        "async",
        "await",
        "break",
        "class",
        "continue",
        "def",
        "del",
        "elif",
        "else",
        "except",
        "finally",
        "for",
        "from",
        "global",
        "if",
        "import",
        "in",
        "is",
        "lambda",
        "nonlocal",
        "not",
        "or",
        "pass",
        "raise",
        "return",
        "try",
        "while",
        "with",
        "yield",
    }
)


def _app_symbol_definitions(root: pathlib.Path = REPO_ROOT) -> dict[str, frozenset[str]]:
    """Every top-level name in crawlutron/safe_url packages, mapped to its defining module file."""
    definitions: dict[str, set[str]] = {}
    for pkg_root in (
        root / "packages" / "core" / "src" / "crawlutron",
        root / "packages" / "safe-url" / "src" / "safe_url",
    ):
        for path in discovered_files(pkg_root, "*.py"):
            tree = canonical_tree(path)
            relative = path.relative_to(root).as_posix()
            for node in tree.body:
                if isinstance(node, ast.ClassDef | ast.FunctionDef | ast.AsyncFunctionDef):
                    definitions.setdefault(node.name, set()).add(relative)
                elif isinstance(node, ast.Assign):
                    for target in node.targets:
                        if isinstance(target, ast.Name):
                            definitions.setdefault(target.id, set()).add(relative)
                elif isinstance(node, ast.AnnAssign) and isinstance(node.target, ast.Name):
                    definitions.setdefault(node.target.id, set()).add(relative)
    return {name: frozenset(modules) for name, modules in definitions.items()}


def _symbol_defined_in(tree: ast.Module, symbol: str) -> bool:
    """Whether ``symbol`` is defined at top level of the given module tree."""
    for node in tree.body:
        if isinstance(node, ast.ClassDef | ast.FunctionDef | ast.AsyncFunctionDef) and node.name == symbol:
            return True
        if isinstance(node, ast.Assign) and any(
            isinstance(t, ast.Name) and t.id == symbol for t in node.targets
        ):
            return True
        if isinstance(node, ast.AnnAssign) and isinstance(node.target, ast.Name) and node.target.id == symbol:
            return True
    return False


def _doc_symbol_offenders(
    root: pathlib.Path = REPO_ROOT,
    app_root: pathlib.Path = REPO_ROOT,
    documents: list[str] | None = None,
    symbols: dict[str, frozenset[str]] | None = None,
) -> list[str]:
    """Backticked crawlutron symbols in live docs must resolve to definitions."""
    if symbols is None:
        symbols = _app_symbol_definitions(app_root)
    docs = _live_documents() if documents is None else documents
    offenders: list[str] = []
    contents = discovered_files(root, "*.md", include_content=True)
    for name in docs:
        document = root / name
        text = contents[document]
        for span in re.findall(r"`([^`\n]+)`", text):
            candidate = span.strip()
            if not candidate:
                continue
            if _is_app_symbol_reference(candidate):
                offenders.extend(_check_dotted_symbol(name, candidate, app_root))
                continue
            if name != "CONTRIBUTING.md":
                continue
            offenders.extend(_check_bare_symbol(name, candidate, symbols))
    return offenders


def _check_dotted_symbol(name: str, candidate: str, app_root: pathlib.Path) -> list[str]:
    """Offenders for one dotted ``app...symbol`` reference."""
    parts = candidate.replace("/", ".").split(".")
    if len(parts) < 3:
        return []
    symbol = parts[-1]
    for src_root, pkg_dir in (
        (app_root / "packages" / "core" / "src", "crawlutron"),
        (app_root / "packages" / "safe-url" / "src", "safe_url"),
    ):
        full_module_path = src_root / pkg_dir / pathlib.Path(*parts[1:]).with_suffix(".py")
        if full_module_path.exists():
            return []
        module_path = src_root / pkg_dir / pathlib.Path(*parts[1:-1]).with_suffix(".py")
        if module_path.exists():
            contents = discovered_files(module_path.parent, module_path.name, include_content=True)
            tree = ast.parse(contents[module_path])
            if _symbol_defined_in(tree, symbol):
                return []
            return [f"{name}: `{candidate}` symbol not defined in {module_path.relative_to(app_root)}"]
    return [f"{name}: `{candidate}` module does not exist"]


def _check_bare_symbol(name: str, candidate: str, symbols: dict[str, frozenset[str]]) -> list[str]:
    """Offenders for one bare identifier in CONTRIBUTING.md."""
    if not _BARE_IDENT.match(candidate):
        return []
    if candidate.isupper() or candidate in _NON_SYMBOL_WORDS:
        return []
    defining = symbols.get(candidate, frozenset())
    if defining:
        return []
    return [f"{name}: `{candidate}` names no app symbol"]


def _make_ghost_citation_probe():
    detector = _doc_symbol_offenders

    def probe() -> list[str]:
        """A synthetic doc citing one ghost module and one ghost bare symbol."""
        with tempfile.TemporaryDirectory() as directory:
            root = pathlib.Path(directory)
            (root / "CONTRIBUTING.md").write_text(
                "See ``crawlutron/ghost_module.configure_service_logging``.\n"
                "And ``_ghost_symbol`` is also gone.\n",
                encoding="utf-8",
            )
            return detector(
                root=root,
                documents=["CONTRIBUTING.md"],
                symbols=_app_symbol_definitions(),
            )

    return probe


_ghost_citation_probe = _make_ghost_citation_probe()


DOC_SYMBOLS_RESOLVE_TO_DEFINITIONS = Rule(
    name="doc-symbols-resolve-to-definitions",
    find=_doc_symbol_offenders,
    summary=(
        "A backticked app symbol in a live doc must name something app/ actually defines, "
        "so a rename or deletion can't leave docs citing ghosts."
    ),
    # The detector reads doc FILES (root/documents/symbols), not a canonical_tree tree, so the
    # snippet proofs cannot drive it; Direct runs the detector against a synthetic ghost doc.
    proof_path=REPO_ROOT / "CONTRIBUTING.md",
    bite=lambda: Direct(_ghost_citation_probe, marker="names no app symbol", count=2),
    clean=None,
)


def test_live_doc_json_request_examples_validate():
    assert not (failures := _doc_example_offenders()), "; ".join(failures)


def test_doc_example_gate_bites(tmp_path):
    """The gate must reject a request example the live model refuses."""
    assert _doc_example_offenders() == []
    (tmp_path / "doc_ghost.md").write_text(
        '```json\n{"url": "https://example.com/a", "request_profile": {}}\n```\n',
        encoding="utf-8",
    )
    offenders = _doc_example_offenders(root=tmp_path, documents=["doc_ghost.md"])
    assert len(offenders) == 1, (
        "a request example a model rejects must produce exactly one offender "
        f"(one doc, one fence): got {offenders}"
    )
    assert "rejected by CrawlRequest" in offenders[0], offenders


def test_doc_example_gate_spares_non_request_fences(tmp_path):
    """Response shapes and non-JSON fences are not requests and must not fire."""
    (tmp_path / "doc_ghost.md").write_text(
        '```json\n{"request_id": "a", "results": [{"url": "https://example.com/a"}]}\n```\n'
        "```\nnot json at all\n```\n"
        '```json\n{"url": "https://example.com/a"}\n```\n',
        encoding="utf-8",
    )
    assert _doc_example_offenders(root=tmp_path, documents=["doc_ghost.md"]) == []


def _compose_file() -> pathlib.Path:
    return REPO_ROOT / "docker-compose.yml"


def _deployment_knobs(manifest: pathlib.Path | None = None) -> set[str] | None:
    """Knobs the compose manifest sets, and the container runs with.

    The later, more consequential declaration than ``.env.example``;
    parameterised so the bite mutates a copy, not the descriptor."""
    manifest = manifest if manifest is not None else _compose_file()
    if not manifest.exists():
        return None
    contents = discovered_files(manifest.parent, manifest.name, include_content=True)
    return {
        name
        for line in contents[manifest].splitlines()
        if not line.lstrip().startswith("#")
        for name in _KNOB_PATTERN.findall(line)
    }


def test_deployment_manifest_sets_no_dead_knob():
    """A key compose sets that nothing reads is the quietest failure here.

    Not a crash or 5xx: the default silently wins and nothing surfaces it.
    Checked against the same consumer set ``.env.example`` uses."""
    declared = _deployment_knobs()
    if declared is None:
        pytest.skip("no compose manifest in this tree")
    dead = sorted(declared - _consumed_knobs())
    assert not dead, f"compose sets knobs nothing reads: {', '.join(dead)}"


def test_document_enumeration_uses_relative_not_absolute_parts(monkeypatch, tmp_path):
    """Relative-path enumeration survives a ``work/``-prefixed checkout root;

    the names returned are relative to the root given, so a fallback to the
    real root fails this test instead of going green on 52 real documents.
    """
    fake_root = tmp_path / "home" / "runner" / "work" / "crawlutron" / "crawlutron"
    fake_root.mkdir(parents=True)
    (fake_root / "README.md").write_text("# readme\n", encoding="utf-8")
    (fake_root / "CONTRIBUTING.md").write_text("# contribute\n", encoding="utf-8")
    monkeypatch.setattr("tests._workflow_documents.REPO_ROOT", fake_root)
    docs = _markdown_documents()
    assert docs == ["CONTRIBUTING.md", "README.md"], (
        f"enumeration leaked the real root or dropped a document: {docs}"
    )


def test_live_documents_are_derived_not_enumerated():
    """The gate on the gate: coverage must equal the tree.

    A new document must arrive covered -- the failure a hand-kept list cannot
    catch, when one audit sat outside the original nine with seven dead paths."""
    assert set(_live_documents()) | set(_DOC_REFERENCE_EXCLUSIONS) == set(_markdown_documents())
    assert not (stale := set(_DOC_REFERENCE_EXCLUSIONS) - set(_markdown_documents())), stale


def test_live_docs_point_at_paths_that_exist():
    assert not (failures := _broken_doc_reference_offenders()), "; ".join(failures)


_CLAIM_MATRIX = (
    # cited span, files on disk, gitignore globs, must the gate red?
    ("AGENTS.md", ("AGENTS.md",), ("AGENTS.md",), True),
    ("cache/", ("cache/block.bin",), ("cache/",), True),
    ("scripts/git_files.py", ("scripts/git_files.py",), (), False),
    ("scripts/", ("scripts/git_files.py",), (), False),
    ("empty_dir/", ("empty_dir/block.bin",), ("empty_dir/",), True),
    ("ghost/module.py:42-50", (), (), True),
    ("scripts/git_files.py:42-50", ("scripts/git_files.py",), (), False),
    ("Docs/README.md", ("docs/README.md",), (), True),
    (".venv/", (), (), False),
)


def _scratch_doc_repo(root: pathlib.Path, present: tuple[str, ...], ignored: tuple[str, ...]) -> None:
    """A real git repository: a tracked-path claim has no honest stand-in oracle."""
    (root / ".gitignore").write_text("\n".join(ignored) + "\n", encoding="utf-8")
    for name in present:
        path = root / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text("x\n", encoding="utf-8")
    run_git("init", "--quiet", root=root)
    run_git("add", "-A", root=root)


@pytest.mark.parametrize(("cited", "present", "ignored", "must_red"), _CLAIM_MATRIX)
def test_a_doc_claim_is_judged_by_the_tree_not_the_disk(tmp_path, cited, present, ignored, must_red):
    """A cited path must be tracked: a gitignored file exists on a laptop and nowhere in CI."""
    _scratch_doc_repo(tmp_path, present, ignored)
    (tmp_path / "probe.md").write_text(f"See `{cited}`.\n", encoding="utf-8")
    run_git("add", "-A", root=tmp_path)
    offenders = _broken_doc_reference_offenders(root=tmp_path, documents=["probe.md"])
    assert bool(offenders) is must_red, offenders
    if must_red:
        assert "probe.md" in offenders[0] and cited.split(":")[0] in offenders[0], offenders


def test_doc_symbols_resolve_to_definitions():
    """Live docs cite no app symbols that don't exist."""
    assert not (failures := _doc_symbol_offenders()), "; ".join(failures)


def test_doc_symbol_detector_bites(tmp_path):
    """The gate must catch a stale dotted path and a stale bare symbol.

    The rule's detector reads doc FILES, not a canonical_tree tree, so its bite is a
    synthetic ghost citation in a copy, not a parseable snippet."""
    symbols = _app_symbol_definitions()
    assert _doc_symbol_offenders(symbols=symbols) == []
    (tmp_path / "CONTRIBUTING.md").write_text(
        "See ``crawlutron/ghost_module.configure_service_logging``.\nAnd ``_ghost_symbol`` is also gone.\n",
        encoding="utf-8",
    )
    offenders = _doc_symbol_offenders(root=tmp_path, documents=["CONTRIBUTING.md"], symbols=symbols)
    assert any("module does not exist" in hit for hit in offenders), offenders
    assert any("names no app symbol" in hit for hit in offenders), offenders
    ghost_root = tmp_path / "ghosts"
    ghost_root.mkdir()
    (ghost_root / "app_transport_ghost.md").write_text(
        "See ``crawlutron/transport.robots_parse.no_such_symbol_xyz``.\n",
        encoding="utf-8",
    )
    offenders = _doc_symbol_offenders(root=ghost_root, documents=["app_transport_ghost.md"], symbols=symbols)
    assert any("symbol not defined in" in hit for hit in offenders), offenders


def test_doc_symbol_detector_spared_clean_references(tmp_path):
    """Real symbols and non-symbol bare words don't fire the gate."""
    symbols = _app_symbol_definitions()
    document = REPO_ROOT / "CONTRIBUTING.md"
    content = discovered_files(document.parent, document.name, include_content=True)[document]
    (tmp_path / "CONTRIBUTING.md").write_text(
        content
        + "\nSee ``safe_url/host_policy.HostPolicy`` and ``filter_js_endpoints``.\n"
        + "And ``git``, ``main`` and ``PEP 8`` are not symbols.\n",
        encoding="utf-8",
    )
    assert _doc_symbol_offenders(root=tmp_path, documents=["CONTRIBUTING.md"], symbols=symbols) == []


def test_a_dotted_citation_naming_a_real_nested_module_passes(tmp_path):
    """crawlutron.<pkg>.<module> cites a module file, not a symbol in one."""
    (tmp_path / "probe.md").write_text(
        "Build it via ``crawlutron/config/settings.CrawlerSettings``; module: "
        "``crawlutron/config/settings``.\n",
        encoding="utf-8",
    )
    assert _doc_symbol_offenders(root=tmp_path, documents=["probe.md"]) == []
