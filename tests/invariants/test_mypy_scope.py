"""The mypy scope covers every test module it claims (#314: widened to ``tests``)."""

from __future__ import annotations

import configparser
import fnmatch
from functools import cache

import pytest

from tests._walk_primitives import get_test_roots as derived_test_roots
from tests._walk_primitives import import_roots, member_src_roots, read_file_text, root_module_files
from tests.chokepoint_paths import REPO_ROOT
from tests.invariants._mypy_scope_helpers import (
    _jsonc_load_source,
    _top_module,
    checked_module_tops,
    global_waivers,
    pattern_module,
    waiver_sections,
)

_MYPY_INI = REPO_ROOT / "mypy.ini"
_MYPY_SOURCE = read_file_text(_MYPY_INI)
#: The derived test scope terms mypy.ini must carry; one per python-bearing
#: test home (the flat ``tests`` plus each ``packages/<member>/tests``).
_TEST_TERMS = set(derived_test_roots())


def _declared_scope_files() -> str:
    """The value of mypy.ini's ``files`` key, read as INI so the key is named."""
    parser = configparser.ConfigParser()
    parser.read(_MYPY_INI)
    return parser["mypy"]["files"]


def _declared_scope_terms() -> tuple[str, ...]:
    """The ``files`` value's terms, comma-split and stripped."""
    return tuple(term.strip() for term in _declared_scope_files().split(","))


def _mypy_path_terms() -> tuple[str, ...]:
    """The ``mypy_path`` value's terms, colon-split and stripped."""
    parser = configparser.ConfigParser()
    parser.read(_MYPY_INI)
    return tuple(term.strip() for term in parser["mypy"]["mypy_path"].split(":"))


#: mypy's checked module names: ``files`` terms plus ``mypy_path`` roots, with empty
#: terms filtered as the planted-source door does, so a stray comma reds a scope test.
_FIRST_PARTY = checked_module_tops(
    tuple(term for term in (*_declared_scope_terms(), *_mypy_path_terms()) if term),
    REPO_ROOT,
)


def _test_terms() -> tuple[str, ...]:
    """The currently declared test-scope terms (the ``files`` terms that also
    name a derived test home), sorted."""
    return tuple(sorted(set(_declared_scope_terms()) & _TEST_TERMS))


def _production_scope_terms() -> set[str]:
    """The ``files`` terms that are not test-scope terms, as a set."""
    return set(_declared_scope_terms()) - _TEST_TERMS


def _tree_test_modules() -> tuple[str, ...]:
    """Every test module under a derived test home, as repo-relative posix strings."""
    modules: list[str] = []
    for root in derived_test_roots():
        base = REPO_ROOT / root
        for path in base.rglob("*.py"):
            relative = path.relative_to(REPO_ROOT).as_posix()
            if "__pycache__" not in relative:
                modules.append(relative)
    return tuple(sorted(modules))


def _scope_matches(module: str) -> bool:
    """Whether the scope's terms reach ``module``: a term matches a module when the
    module lives under that term's directory (mypy's ``files`` is directory-rooted)."""
    return any(module == term or module.startswith(f"{term}/") for term in _declared_scope_terms())


def test_the_scope_names_the_tests_tree() -> None:
    """mypy.ini must scope every derived test home, not a private-module glob that
    leaves every public test module checked only by transitive-import luck."""
    terms = set(_declared_scope_terms())
    missing = sorted(_TEST_TERMS - terms)
    assert not missing, (
        "mypy.ini files = "
        + _declared_scope_files()
        + " is missing the derived test scope terms "
        + str(missing)
        + "; a test module outside every named set is checked by luck"
    )


def test_the_scope_reaches_every_test_module_the_tree_holds() -> None:
    """The scope is total over tests/, module by module: every test module in the
    tree must be matched by a declared term, so a newly added module is evidence."""
    uncovered = sorted(module for module in _tree_test_modules() if not _scope_matches(module))
    assert not uncovered, (
        "mypy.ini files = "
        + _declared_scope_files()
        + " does not reach the test modules "
        + str(uncovered)
        + "; a module outside every declared term is checked only by luck"
    )


def test_the_scope_covers_the_real_test_tree() -> None:
    """The term is not vestigial: the subtrees it claims must actually hold test
    modules, and the reach proof's module must exist."""
    subtrees = {module.rsplit("/", 1)[0] for module in _tree_test_modules()}
    assert "tests" in subtrees, "the flat tests/ subtree is gone from the scope's reach"
    assert "tests/invariants" in subtrees, (
        "the invariants subtree is gone from the scope's reach; re-ground this gate in the live tree"
    )
    assert (REPO_ROOT / "tests" / "_policy_factories.py").exists(), (
        "the reach proof's module is gone; re-ground this gate in the live tree"
    )
    assert (REPO_ROOT / "packages" / "core" / "tests" / "admission_kernel").is_dir(), (
        "the first per-package test home is gone from the scope's reach; re-ground this gate in the live tree"
    )


def test_the_old_harness_glob_scope_fails_the_gate() -> None:
    """The pre-#314 scope (production + the private-module glob) fails the invariant:
    it left every public test module outside the checker."""
    old_terms = set("crawlutron, tests/**/_*.py".split(","))
    assert not (_TEST_TERMS & old_terms), "the old scope must not reach any derived test home"


def test_declared_test_scope_terms_equal_the_derived_test_roots() -> None:
    """The test-scope terms in mypy.ini EQUAL the derived test roots, so a new
    ``packages/<member>/tests`` home is picked up by mypy without a hand-edit (#908)."""
    assert _test_terms() == tuple(sorted(_TEST_TERMS)), (
        "mypy.ini files test terms "
        + repr(_test_terms())
        + " must equal the derived test roots "
        + repr(sorted(_TEST_TERMS))
    )


def test_declared_scope_equals_derived_roots() -> None:
    """mypy.ini ``files`` EQUALS the derived surface (import roots + test roots) -- a
    new uv member is picked up by mypy automatically, never a hand-edit (#906)."""
    parser = configparser.ConfigParser()
    parser.read(_MYPY_INI)
    declared = set(term.strip() for term in parser["mypy"]["files"].split(","))
    derived = set(import_roots()) | set(derived_test_roots()) | set(root_module_files())
    assert declared == derived, (
        "mypy.ini files = "
        + parser["mypy"]["files"]
        + " must equal the derived surface "
        + repr(sorted(derived))
    )


def test_production_scope_terms_equal_the_derived_import_roots() -> None:
    """mypy.ini production terms EQUAL the derived import roots plus root modules
    (#906, owner 2026-11-12); a moved or new member reds here by name, never a hand-edit."""
    root_terms = set(import_roots()) | set(root_module_files())
    assert _production_scope_terms() == root_terms, (
        "mypy.ini files production terms must equal the derived import and root-module terms; got "
        + repr(sorted(_production_scope_terms()))
        + " vs derived "
        + repr(sorted(root_terms))
    )


def test_mypy_path_is_the_member_src_roots_and_script_homes() -> None:
    """mypy_path is derived, not hand-kept: every member src root plus the script homes.

    The src roots are the explicit package bases that keep member module names stable
    while the root module (conftest.py) stays uniquely named.
    """
    derived = {path.relative_to(REPO_ROOT).as_posix() for path in member_src_roots()} | {
        "scripts",
        "scripts/release",
    }
    assert set(_mypy_path_terms()) == derived, (
        "mypy_path must equal the member src roots plus the script homes; got "
        + repr(sorted(_mypy_path_terms()))
        + " vs derived "
        + repr(sorted(derived))
    )


def test_every_derived_import_root_is_a_scope_term() -> None:
    """The derive-forbid-everything direction, named so a planted mutation bites: a
    derived import root must never be silently dropped from mypy's scope."""
    terms = set(_declared_scope_terms())
    missing = sorted(set(import_roots()) - terms)
    assert not missing, f"derived import roots missing from mypy.ini files: {missing}"


def test_no_scope_term_is_foreign_to_the_derivation() -> None:
    """The no-stale-literal direction: a ``files`` term that names no derived root
    (import or root module) is a hand-typed orphan (``crawlutron_sdk`` after #898)."""
    foreign = sorted(_production_scope_terms() - set(import_roots()) - set(root_module_files()))
    assert not foreign, f"mypy.ini files terms that are not derived roots: {foreign}"


_PYRIGHT_CONFIG = REPO_ROOT / "pyrightconfig.json"


def _pyright_include_terms() -> set[str]:
    """The ``include`` terms of pyrightconfig.json (JSONC), as a set."""
    include = _jsonc_load_source(_PYRIGHT_CONFIG.read_text(encoding="utf-8"))["include"]
    assert isinstance(include, list) and all(isinstance(t, str) for t in include), (
        f"pyrightconfig.json include is not a string list: {include!r}"
    )
    return set(include)


def test_pyright_include_covers_every_derived_import_root() -> None:
    """pyrightconfig include globs reach every derived import root (#1648): the hook
    is named whole-tree, so a member the globs miss is analyzed by luck."""
    include = _pyright_include_terms()
    assert include, "pyrightconfig.json include is empty; basedpyright would analyze nothing"
    uncovered = sorted(root for root in import_roots() if not _covered_by(include, root))
    assert not uncovered, f"pyrightconfig.json include leaves these import roots uncovered: {uncovered}"


def _covered_by(include: set[str], root: str) -> bool:
    """Whether a member-src glob covers ``root``: some ancestor dir of it matches a term.

    The include glob names the member's src directory, so every module nested below it
    is covered whatever its depth -- no per-member literal path is needed."""
    parts = root.split("/")
    return any(
        fnmatch.fnmatch("/".join(parts[:depth]), term)
        for term in include
        for depth in range(1, len(parts) + 1)
    )


def test_pyright_include_is_the_member_glob_not_a_literal_list() -> None:
    """A literal per-member list is what drifted from its own documentation; the
    derived form is the uv members glob, so a new member needs no config edit."""
    include = _pyright_include_terms()
    assert all("*" in term for term in include), (
        "pyrightconfig.json include must be derived globs, not literal per-member paths: "
        + repr(sorted(include))
    )
    literal = sorted(term for term in include if term in set(import_roots()))
    assert not literal, f"pyrightconfig.json include names literal import roots: {literal}"


def test_a_member_outside_the_globs_is_uncovered() -> None:
    """The bite: a member tree the globs do not name must be reported uncovered."""
    assert not _covered_by({"packages/*/src", "apps/*/src"}, "vendor/tool/src/tool"), (
        "a member outside the package/apps globs must be uncovered"
    )
    assert _covered_by({"packages/*/src", "apps/*/src"}, "packages/core/src/crawlutron")


def test_a_nested_import_root_under_a_glob_is_covered() -> None:
    """Coverage is about the src dir the glob names, not the module's depth: a nested
    import root under ``packages/*/src`` is covered without a literal path."""
    assert _covered_by({"packages/*/src"}, "packages/core/src/crawlutron/deep")


def test_exhaustiveness_stays_compile_enforced() -> None:
    """A closed taxonomy needs warn_unreachable: a missing arm must redden mypy."""
    parser = configparser.ConfigParser()
    parser.read(_MYPY_INI)
    assert parser["mypy"].getboolean("warn_unreachable") is True, (
        "mypy.ini warn_unreachable must stay True: a closed dispatch that forgot a member would silently pass"
    )


@cache
def _scope_tops(source: str) -> frozenset[str]:
    """The module tops mypy checks for ONE config source: its ``files`` plus
    ``mypy_path`` terms, resolved against the repo. The planted text is the input."""
    parser = configparser.ConfigParser()
    parser.read_string(source)
    if not parser.has_section("mypy"):
        return frozenset()
    terms = (
        *filter(None, (part.strip() for part in parser["mypy"].get("files", "").split(","))),
        *filter(None, (part.strip() for part in parser["mypy"].get("mypy_path", "").split(":"))),
    )
    return checked_module_tops(terms, REPO_ROOT)


def _first_party_sections(source: str) -> tuple[str, ...]:
    """The ``[mypy-<pattern>]`` sections whose module mypy itself checks or can reach."""
    return tuple(
        sorted(
            section
            for section, pattern in waiver_sections(source)
            if pattern_module(pattern) in _scope_tops(source)
        )
    )


def _shipped_scope_offenders(source: str) -> tuple[str, ...]:
    """Every waiver one config carries: first-party sections by name, then the
    ``[mypy]`` global keys. Both halves are checked, so one door cannot mask the other."""
    return (*_first_party_sections(source), *global_waivers(source))


def test_a_root_level_file_is_named_by_its_stem_not_the_checkout_directory(tmp_path) -> None:
    """Kills the checkout-dir-name mutant: a worktree named like a dependency must not
    turn that dependency's mypy exemption into a first-party offender."""
    checkout = tmp_path / "camoucat"
    checkout.mkdir()
    assert _top_module(checkout / "conftest.py") == "conftest"
    package = checkout / "pkg"
    package.mkdir()
    (package / "__init__.py").write_text("", encoding="utf-8")
    (package / "leaf.py").write_text("", encoding="utf-8")
    assert _top_module(package / "leaf.py") == "pkg"


def test_no_untyped_section_names_a_first_party_module() -> None:
    """QUIET half: a real third-party carve-out is admitted, a first-party one refused.

    A section for a module mypy already checks (``files`` plus ``mypy_path``) can only
    hide a broken import; mypy reports such a section as unused.
    """
    offenders = _shipped_scope_offenders(_MYPY_SOURCE)
    assert not offenders, (
        "mypy.ini waives typing inside its own checked scope: "
        + repr(offenders)
        + "; delete the section or key, the module is first party"
    )


def test_a_global_waiver_is_refused_by_name() -> None:
    """Kills the sections-only mutant: ``[mypy] ignore_errors`` lifts the check over the
    whole checked scope, so a census that only reads ``[mypy-<pattern>]`` admits it."""
    planted = "[mypy]\nfiles = tests\nignore_errors = True\n"
    assert _shipped_scope_offenders(planted) == ("ignore_errors",)
    quiet = "[mypy]\nfiles = tests\nfollow_imports = normal\n"
    assert _shipped_scope_offenders(quiet) == (), "a non-waiving follow_imports must stay quiet"


def test_a_follow_imports_skip_is_a_global_waiver() -> None:
    """``follow_imports = skip`` stops analysis of every import the scope names."""
    assert global_waivers("[mypy]\nfollow_imports = skip\n") == ("follow_imports",)


def test_the_checked_scope_includes_every_config_declared_tree() -> None:
    """The derivation's own inputs are on trial: the flat test home (``files``) and the
    ``mypy_path`` script roots are config-declared first-party trees, and the walk also
    reaches a product member, so the set cannot be the two declared terms alone."""
    expected = {"tests", "scripts", "crawlutron"}
    assert expected <= _FIRST_PARTY, f"mypy's checked scope lost {sorted(expected - _FIRST_PARTY)}"


def test_a_scope_term_that_names_no_python_file_is_refused(tmp_path) -> None:
    """Kills the silent-empty-term mutant: a glob or a term naming a tree with no python
    file contributes zero tops, so the guard would read agreement from a scope it never
    derived. The empty term is built here, so tree growth cannot un-kill the row."""
    with pytest.raises(ValueError, match="is not a repo-relative directory or file"):
        checked_module_tops(("tests/**/*.py",), REPO_ROOT)
    (tmp_path / "no_python_here").mkdir()
    (tmp_path / "no_python_here" / "notes.md").write_text("text\n")
    with pytest.raises(ValueError, match="names no tracked python file"):
        checked_module_tops(("no_python_here",), tmp_path)
    with pytest.raises(ValueError, match="is empty"):
        checked_module_tops(("",), REPO_ROOT)


def test_planted_test_and_script_sections_are_refused() -> None:
    """Kills the import-roots-only mutant: a waiver on ``[mypy-tests.*]`` or
    ``[mypy-scripts.*]`` hides a broken import in mypy's own checked scope."""
    planted = (
        "[mypy]\nfiles = tests\nmypy_path = scripts\nignore_errors = True\n\n"
        "[mypy-tests.*]\nignore_missing_imports = True\n\n[mypy-scripts.*]\nignore_missing_imports = True\n"
    )
    assert _shipped_scope_offenders(planted) == ("mypy-scripts.*", "mypy-tests.*", "ignore_errors")


def test_a_planted_first_party_waiver_outside_mypy_path_is_refused() -> None:
    """Kills the files-only mutant: ``crawlutron`` is checked through ``files``, not
    ``mypy_path``, so a census built from the path roots alone admits its waiver. The
    near miss stays quiet: ``crawl`` is a different module, never a prefix match.
    """
    refused = (
        "[mypy]\nfiles = packages/core/src/crawlutron\n\n[mypy-crawlutron.models.*]\nignore_errors = True\n"
    )
    assert _shipped_scope_offenders(refused) == ("mypy-crawlutron.models.*",)
    near_miss = "[mypy]\nfiles = packages/core/src/crawlutron\n\n[mypy-crawl.*]\nignore_errors = True\n"
    assert _shipped_scope_offenders(near_miss) == (), "a different top-level module must stay admitted"


def test_import_roots_are_a_subset_of_the_checked_scope() -> None:
    """One equivalence, so a new member is covered for free: every derived import-root
    top name must be inside mypy's checked set."""
    tops = {root.rsplit("/", 1)[-1] for root in import_roots()}
    assert tops <= _FIRST_PARTY, f"import roots outside mypy's checked scope: {sorted(tops - _FIRST_PARTY)}"


def test_a_planted_first_party_section_is_the_input_that_reds_the_guard() -> None:
    """Bites: the guard must NAME a first-party section and admit a foreign one, so
    ''no section'' cannot read as ''no offender'': the two verdicts differ."""
    planted = (
        "[mypy]\nfiles = packages/core/src/crawlutron, packages/safe-url/src/safe_url\n\n"
        "[mypy-safe_url.*]\nignore_missing_imports = True\n"
    )
    assert _first_party_sections(planted) == ("mypy-safe_url.*",)
    foreign = (
        "[mypy]\nfiles = packages/core/src/crawlutron, packages/safe-url/src/safe_url\n\n"
        "[mypy-yoyo.*]\nignore_missing_imports = True\n"
    )
    assert _first_party_sections(foreign) == (), "a genuine third-party carve-out must stay admitted"
