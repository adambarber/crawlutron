"""The suite reaches a ``crawlutron`` module only through a public name.

A private name is the owner's seam; a test that needs a name the module does not
make public is asking the module to widen its promise, not a reach to excuse."""

from __future__ import annotations

import ast
import pathlib

import pytest

from tests._walk_primitives import import_roots
from tests.chokepoint_paths import APP_ROOT, REPO_ROOT, relative_posix
from tests.chokepoint_walks import canonical_tree, from_imports, tree_paths_under, trees_under
from tests.invariants._private_imports_walk import (
    _cross_module_reach_keys,
    _private_app_names,
)
from tests.invariants._shared import _private_from_import_names, module_level_bindings
from tests.rules import Bites, Registry, Rule

_TESTS_DIR = REPO_ROOT / "tests"

# Conftest is where the harness reaches the process lifecycle it started, and it is the one file whose imports
# are plumbing rather than assertions.
_LIFECYCLE_OWNER = "conftest"


def _undeclared_private_import_offenders(tree: ast.Module, path: pathlib.Path) -> list[str]:
    relative = relative_posix(path)
    where = " (harness owner)" if path.name == _LIFECYCLE_OWNER else ""
    return [
        f"{relative}{where}:{lineno}: {key} is a private app name with no public door"
        for key, lineno in sorted(_private_app_names(tree).items())
    ]


PRIVATE_IMPORT_LEDGER = Rule(
    name="the-suite-imports-only-public-app-names",
    find=_undeclared_private_import_offenders,
    summary=(
        "imports or reads a private app name, by attribute or by a literal getattr/setattr/delattr; "
        "every module under tests/ is in scope, conftest included; a private name is the owner's "
        "seam, so the test needs a public door through the module's own surface"
    ),
    scope=lambda *, exclude: tree_paths_under(_TESTS_DIR),
    surface=tree_paths_under(_TESTS_DIR),
    bite=lambda: (
        # An undeclared weld: the gate is the only thing standing between this and a test whose import is
        # invisible to a reviewer of the module it reaches.
        "from crawlutron.transport.browser import _undeclared_probe_name\n",
        # And the `import x.y` / `x.y._name` form, which reaches the same private name through a module object
        # instead of a from-import.
        "import crawlutron.orchestration.engine\nassert crawlutron.orchestration.engine._undeclared_probe\n",
        # And the string form, which is how the suite actually substitutes most of what it reaches: the
        # private name is a literal argument, so a detector reading imports and attribute reads sees nothing
        "import crawlutron.orchestration.engine as engine\n\n"
        'monkeypatch.setattr(engine, "_undeclared_probe_name", lambda: None)\n',
        # An instance private: `cache._index` has no module in its own spelling, so only the base's type
        # (an app class) can pin the reach to the class that owns the member.
        "from crawlutron.transport.content_cache import ContentCache\n\n"
        'cache = ContentCache("/tmp/x")\n\nassert cache._undeclared_probe_index\n',
        # And the string-FIRST form, where the target is the first argument, not the replacement.
        "import pytest\n\n"
        'monkeypatch.setattr("crawlutron.service.job_runner._undeclared_probe", lambda: None)\n',
        # And the getattr form: the private name is a literal argument, invisible to an attribute-only walk.
        "import crawlutron.orchestration.engine as engine\n\n"
        'reach = getattr(engine, "_undeclared_probe_name")\n',
    ),
    clean=lambda: (
        # A public name is the whole point -- it carries no exemption.
        "from crawlutron.orchestration.engine import crawl_request\n",
        # The doc-extraction executor's public teardown is callable.
        "from crawlutron.extraction.content import shutdown_doc_extraction_executor\n",
        # A name from outside app/ is not this rule's business.
        "from crawlutron.models.crawl_result import EngineCrawlResult\n",
        # A public name through a bound module object is the same name publicly, so it needs no row either.
        "import crawlutron.extraction.content as extraction\n\nvalue = extraction.extract_content\n",
        # And the same exemption for the string form: a private name on a *test* module, patched by string, is
        # the suite substituting its own double.
        "import tests.membership_gate as gate\n\n"
        'monkeypatch.setattr(gate, "_local_probe_name", lambda: None)\n',
        # A PUBLIC member on an crawlutron-class instance is not a weld.
        "from crawlutron.transport.content_cache import ContentCache\n\n"
        'cache = ContentCache("/tmp/x")\n\nassert cache.cache_dir\n',
        # A private member on an unrelated local object is not an app reach.
        "class _LocalProbe:\n    def __init__(self):\n        self._probe = 1\n\n"
        "p = _LocalProbe()\n\nassert p._probe\n",
        # A string-first setattr of a PUBLIC app name still needs no row.
        'monkeypatch.setattr("crawlutron.service.job_runner.run_job", fake)\n',
        # A computed attribute name is the stated dynamic hole: only literals resolve.
        "import crawlutron.orchestration.engine as engine\n\n"
        'name = "_undeclared_probe"\n\nreach = getattr(engine, name)\n',
        # A public literal through getattr is the same public name, so it needs no row.
        'import crawlutron.orchestration.engine as engine\n\nreach = getattr(engine, "crawl_request")\n',
    ),
)

RULES = Registry((PRIVATE_IMPORT_LEDGER,))
test_rules_clean, test_rules_bite = RULES.as_tests()


def _module_of(path: pathlib.Path) -> str:
    """A module's import name from its repo path, past the workspace member prefix."""
    relative = relative_posix(path)
    for root in import_roots():
        if relative.startswith(f"{root}/"):
            parts = relative[len(root) + 1 :].removesuffix(".py").split("/")
            return ".".join([root.rsplit("/", 1)[-1], *parts])
    return relative.removesuffix(".py").replace("/", ".")


def _cross_module_private_names(tree: ast.Module, path: pathlib.Path) -> dict[str, int]:
    """``"module.name" -> lineno`` for private names reached across a module boundary.

    ``body_decode.decode_body`` names the owner module, not the bind; a private
    from-import (``from crawlutron.other import _priv``) is the same weld as a read."""
    here = _module_of(path)
    found: dict[str, int] = _private_from_import_names(
        tree, lambda module: module.startswith("crawlutron"), here
    )
    for key, lineno in _cross_module_reach_keys(tree, here):
        if not key.startswith("crawlutron."):
            continue
        owner, _, attr = key.rpartition(".")
        if not owner.startswith("crawlutron") or "." not in owner or not attr.startswith("_"):
            continue
        if owner == here or owner == f"{here}.{attr}":
            continue
        found.setdefault(key, lineno)
    return found


def _cross_module_private_offenders(tree: ast.Module, path: pathlib.Path) -> list[str]:
    return [
        f"{relative_posix(path)}:{lineno}: {key} is private to another module"
        for key, lineno in sorted(_cross_module_private_names(tree, path).items())
    ]


APP_PRIVATE_WELDS = Rule(
    name="app-modules-reach-each-other-through-public-names",
    find=_cross_module_private_offenders,
    summary=(
        "reaches into another module's private name, by attribute or by a literal "
        "getattr/setattr/delattr; a sibling module is a caller, so the name is part of the seam "
        "between them and the module boundary is a fiction until it is public"
    ),
    bite=lambda: (
        "from crawlutron.transport import body_decode\n\ntext = body_decode._undeclared_probe\n",
        # The from-import spelling of the same weld: `from crawlutron.other import _priv` in an app
        # module is a cross-module reach an attribute-only walk never sees.
        "from crawlutron.transport.http_cache import _undeclared_fromimport_probe\n",
        # A private TYPE from-import is the same removable seam.
        "from crawlutron.orchestration.request_pipeline import _UndeclaredPipelineState\n",
        # A same-module class: its home is only known when the walk is told the module it is in.
        "class PooledClient:\n    _bound_loop = None\n\n\n"
        'def read(client: PooledClient):\n    return getattr(client, "_bound_loop", None)\n',
        # The setattr sibling: the write form reaches the same private member.
        "class PooledClient:\n    _bound_loop = None\n\n\n"
        'def write(client: PooledClient):\n    setattr(client, "_bound_loop", None)\n',
    ),
    clean=lambda: (
        # The public name for the same reach.
        "from crawlutron.transport import body_decode\n\ntext = body_decode.decode_body\n",
        # A module's own private name is what private means.
        "def helper():\n    return _internal_step()\n",
        # A cross-module PUBLIC call (drain is this module's public door).
        "from crawlutron.transport import pooled_clients as pool\n\npool.drain_pending_client_closes()\n",
        # A from-import of a PUBLIC name is not a weld.
        "from crawlutron.transport.http_cache import is_expired\n",
        # A sibling function's annotation must not type this function's local: the same name,
        # two scopes, and only the annotated one is an app instance.
        "from crawlutron.transport.pooled_client_release import PooledClient\n\n\n"
        "def typed(client: PooledClient):\n    client.close()\n\n\n"
        'def untyped(client: object):\n    return getattr(client, "_bound_loop", None)\n',
    ),
)

APP_RULES = Registry((APP_PRIVATE_WELDS,))
test_app_rules_clean, test_app_rules_bite = APP_RULES.as_tests()


_SCRIPTS_DIR = REPO_ROOT / "scripts"


def _scripts_private_import_offenders(tree: ast.Module, path: pathlib.Path) -> list[str]:
    """Every private ``crawlutron`` name a ``scripts`` module reaches.

    Same rule of thumb as the test tree: a helper reaching into an ``app``
    private is a weld that needs a public door, and scripts/ was outside this gate."""
    return [
        f"{relative_posix(path)}:{lineno}: {key} is a private app name with no public door"
        for key, lineno in sorted(_private_app_names(tree).items())
    ]


SCRIPTS_PRIVATE_IMPORTS = Rule(
    name="scripts-reach-app-through-public-names",
    find=_scripts_private_import_offenders,
    summary=(
        "a scripts/ module reaches an app private name; the app module should expose "
        "a public door for a caller outside its package"
    ),
    scope=lambda *, exclude: tree_paths_under(_SCRIPTS_DIR),
    surface=tree_paths_under(_SCRIPTS_DIR),
    bite=lambda: (
        "from crawlutron.safety.validation import _undeclared_script_probe\n",
        "import crawlutron.orchestration.engine as engine\n\ncall(engine._private_lift)\n",
    ),
    clean=lambda: (
        # A public app door needs no ledger row.
        "from crawlutron.transport.browser_driver import BrowserDriver\n",
        # A non-app import is not this rule's business.
        "import pathlib\n\nroot = pathlib.Path('.')\n",
    ),
)

SCRIPTS_RULES = Registry((SCRIPTS_PRIVATE_IMPORTS,))
test_scripts_rules_clean, test_scripts_rules_bite = SCRIPTS_RULES.as_tests()


# ----------------------------------------------------------------------- a public name is imported from its
# owner (definition site or declared __all__ re-export)

_OWNER_PUBLIC: dict[str, frozenset[str]] | None = None


def _declared_all(tree: ast.Module) -> set[str]:
    """The module's own ``__all__`` entries: its declared public doors."""
    for node in tree.body:
        if isinstance(node, ast.Assign):
            if not any(isinstance(t, ast.Name) and t.id == "__all__" for t in node.targets):
                continue
        elif isinstance(node, ast.AnnAssign):
            if not (isinstance(node.target, ast.Name) and node.target.id == "__all__"):
                continue
        else:
            continue
        return {str(e.value) for e in getattr(node.value, "elts", ()) if isinstance(e, ast.Constant)}
    return set()


def _module_public_names(tree: ast.Module) -> frozenset[str]:
    """Names a module itself publishes: top-level bindings plus ``__all__``."""
    return frozenset(module_level_bindings(tree) | _declared_all(tree))


def _owner_public_names() -> dict[str, frozenset[str]]:
    """``module -> public names`` for every crawlutron module, canonical_tree once per process."""
    global _OWNER_PUBLIC
    if _OWNER_PUBLIC is None:
        _OWNER_PUBLIC = {_module_of(path): _module_public_names(tree) for path, tree in trees_under(APP_ROOT)}
    return _OWNER_PUBLIC


def _non_owner_public_imports(tree: ast.Module, path: pathlib.Path) -> list[str]:
    """Public crawlutron names this module from-imports from a non-owner module.

    A name imports from its definition site or a ``__all__``-declared re-export;
    anything else is an undeclared pass-through. Private names are the rule above."""
    owners = _owner_public_names()
    here = _module_of(path)
    found: list[str] = []
    app_imports = (
        node
        for node in from_imports(tree)
        if node.module and node.module.startswith("crawlutron") and not node.level
    )
    for node in app_imports:
        assert node.module is not None  # the generator above already filters on it
        owner, _, _leaf = node.module.rpartition(".")
        if owner == here or node.module == here:
            continue
        defined = owners.get(node.module)
        if defined is None:
            continue
        for alias in node.names:
            if alias.name.startswith("_"):
                continue
            if f"{node.module}.{alias.name}" in owners:
                continue
            if alias.name in defined:
                continue
            found.append(
                f"{relative_posix(path)}:{node.lineno}: {node.module}.{alias.name} is not "
                f"{node.module}'s to give -- import it from the module that defines it"
            )
    return found


PUBLIC_OWNER_WELDS = Rule(
    name="app-imports-public-names-from-their-owners",
    find=_non_owner_public_imports,
    summary=(
        "imports a public app name from a module that neither defines it nor declares "
        "the re-export in __all__; import the name from its definition site -- an "
        "undeclared pass-through is a second home for one declaration"
    ),
    bite=lambda: (
        Bites("from crawlutron.safety.validation import HostPolicy\n", "HostPolicy"),
        Bites("from crawlutron.admission.admission import job_max_pages\n", "job_max_pages"),
    ),
    clean=lambda: (
        # The definition site is the whole point.
        "from safe_url.host_policy import HostPolicy\n",
        # A declared __all__ re-export is a public door.
        "from crawlutron.storage.job_store import job_max_pages\n",
        "from crawlutron.transport.http_client_pool import get_async_http_client\n",
        # A submodule import names a module, not a name.
        "from crawlutron.transport import content_cache\n",
        # Relative imports are intra-package.
        "from .job_store_collections import TERMINAL_STATUSES\n",
    ),
)


test_public_owner_welds_clean, test_public_owner_welds_bite = Registry((PUBLIC_OWNER_WELDS,)).as_tests()


def test_annotated_all_declares_public_doors() -> None:
    """A name exported only through an annotated __all__ is still a module's public door."""
    source = "from crawlutron.other import helper\n\n__all__: tuple[str, ...] = ('helper',)\n"
    assert "helper" in _module_public_names(ast.parse(source))


def test_annotated_all_literal_shapes_yield_their_doors() -> None:
    """tuple/list/set literals in an annotated __all__ each declare their doors."""
    for literal in ('("helper",)', '["helper"]', '{"helper"}'):
        source = f"__all__: list[object] = {literal}\n"
        assert _declared_all(ast.parse(source)) == {"helper"}


def test_annotated_all_without_value_yields_no_doors() -> None:
    """__all__ with only an annotation (no value) must not crash and declare no doors."""
    assert _declared_all(ast.parse("__all__: list[str]\n")) == set()


def test_non_all_annassign_is_not_picked_up() -> None:
    """An annotated assignment to a non-__all__ name is not a door declaration."""
    assert _declared_all(ast.parse('helper: str = "x"\n')) == set()


# --------------------------------------------------------------------------- the harness reaches through a
# door, not through the state object

_CONFTEST = _TESTS_DIR / "conftest.py"
_CONFTEST_PATHS = (_CONFTEST,)


def _conftest_paths(*, exclude: frozenset[str] = frozenset()) -> tuple[pathlib.Path, ...]:
    """The single conftest path; path-only, no parse."""
    del exclude
    return _CONFTEST_PATHS


def _conftest_trees(*, exclude: frozenset[str] = frozenset()) -> tuple[tuple[pathlib.Path, ast.Module], ...]:
    """The one tree for ``tests/conftest.py``.

    ``trees_under`` rglobs, so handed a FILE it returns nothing -- green while
    inspecting zero files: the empty-trigger construction error."""
    del exclude
    tree = canonical_tree(_CONFTEST)
    return ((_CONFTEST, tree),)


def _conftest_private_offenders(tree: ast.Module, path: pathlib.Path) -> list[str]:
    """Every private ``crawlutron`` name ``conftest.py`` reaches, with nothing exempted.

    The autouse fixture has no test to be near -- its reaches are plumbing,
    one obligation (mutating process-wide state), no ledger kind describes it."""
    return [
        f"{relative_posix(path)}:{lineno}: {key} is private to another module"
        for key, lineno in sorted(_private_app_names(tree).items())
    ]


CONFTEST_WELDS = Rule(
    name="the-harness-resets-module-state-through-a-public-door",
    find=_conftest_private_offenders,
    scope=_conftest_paths,
    surface=_CONFTEST_PATHS,
    premise=lambda: None if _conftest_trees() else pytest.fail("the conftest scope resolved to no trees"),
    summary=(
        "the autouse fixture reaches into a module to reset process-wide state; the owner should "
        "expose the reset, because a caller obliged to publish a reset has no other way to publish it"
    ),
    bite=lambda: (
        "from crawlutron.transport import pinned_transport as pinned_mod\n"
        "pinned_mod._undeclared_probe.clear()\n",
    ),
    clean=lambda: (
        # The shape this rule exists to force: ask the owner, do not touch the state.
        "from crawlutron.transport import pinned_transport\n\npinned_transport.reset_dns_cache()\n",
        # A public app name is the whole point.
        "from crawlutron.transport import transport\n\ntransport.FetchRequest\n",
        # Not an app import, so not this rule's business.
        "import os\n\nos.environ.get('CRAWLUTRON_LOG_LEVEL')\n",
    ),
)

CONFTEST_RULES = Registry((CONFTEST_WELDS,))
test_conftest_rules_clean, test_conftest_rules_bite = CONFTEST_RULES.as_tests()
