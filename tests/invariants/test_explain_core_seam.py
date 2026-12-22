"""Bifurcation law: one admission-verdict seam, consumed by both doors, AST-locked."""

from __future__ import annotations

import ast

from tests.chokepoint_paths import REPO_ROOT
from tests.chokepoint_walks import app_trees, from_imports, plain_imports, read_file_text

_CORE = REPO_ROOT / "packages/core/src/crawlutron/admission/explain_core.py"
_ADMIT = REPO_ROOT / "packages/core/src/crawlutron/service/admit_endpoint.py"
_ROUTER = REPO_ROOT / "packages/rest/src/crawlutron_rest/api/explain_router.py"
_SAFE_URL_ROOT = REPO_ROOT / "packages/safe-url/src/safe_url/__init__.py"

_VERDICT_PRIMITIVES = frozenset(
    {"_slot_for", "_reason", "host_policy_reason", "host_egress_reason", "admit_with_reason", "scope_allows"}
)


def _imported_modules(tree: ast.Module) -> set[str]:
    modules = {node.module for node in from_imports(tree) if node.module}
    modules.update(alias.name for node in plain_imports(tree) for alias in node.names)
    return modules


def _defined_function_names(tree: ast.Module) -> set[str]:
    """Every function defined at any depth (not only top-level), so a nested
    verdict primitive cannot hide from the bifurcation detector."""
    return {node.name for node in ast.walk(tree) if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef))}


def _imported_names_from(tree: ast.Module, module: str) -> set[str]:
    return {alias.name for node in from_imports(tree) if node.module == module for alias in node.names}


def _safe_url_surface_modules() -> frozenset[str]:
    """The package root plus every safe_url submodule the root re-exports."""
    root_tree = ast.parse(read_file_text(_SAFE_URL_ROOT))
    reexported = {
        node.module
        for node in from_imports(root_tree)
        if node.module is not None and (node.module == "safe_url" or node.module.startswith("safe_url."))
    }
    return frozenset({"safe_url", *reexported})


def _seam_offenders(admit_src: str, router_src: str) -> list[str]:
    """Every bifurcation-law violation in the two door sources."""
    admit_tree = ast.parse(admit_src)
    router_tree = ast.parse(router_src)
    offenders: list[str] = []
    if "crawlutron.admission.explain_core" not in _imported_modules(admit_tree):
        offenders.append("admit_endpoint does not import explain_core")
    if "crawlutron.admission.explain_core" not in _imported_modules(router_tree):
        offenders.append("explain_router does not import explain_core")
    surface = _safe_url_surface_modules()
    for label, tree in (("admit_endpoint", admit_tree), ("explain_router", router_tree)):
        duplicated = _defined_function_names(tree) & _VERDICT_PRIMITIVES
        if duplicated:
            offenders.append(f"{label} defines verdict primitives: {sorted(duplicated)}")
        imported = _imported_modules(tree)
        for module in sorted(surface):
            if module in imported:
                offenders.append(f"{label} imports verdict dependency directly: {module}")
    if "admit_endpoint" in " ".join(_imported_modules(router_tree)):
        offenders.append("explain_router imports admit_endpoint")
    return offenders


def test_both_doors_consume_the_shared_explain_core():
    """Kills forking verdict logic into either door or importing admit_endpoint internals."""
    admit_src = read_file_text(_ADMIT)
    router_src = read_file_text(_ROUTER)
    assert "crawlutron.admission.explain_core" in _imported_modules(ast.parse(admit_src))
    assert "crawlutron.admission.explain_core" in _imported_modules(ast.parse(router_src))
    assert _seam_offenders(admit_src, router_src) == []


def test_the_core_owns_the_verdict_primitives():
    """Kills deleting the shared seam or moving verdict logic back into admit_endpoint."""
    tree = ast.parse(read_file_text(_CORE))
    defined = _defined_function_names(tree)
    assert {"admit_url", "explain_url", "known_reasons"}.issubset(defined)
    assert "host_policy_reason" in _imported_names_from(tree, "safe_url.host_policy")
    assert "host_egress_reason" in _imported_names_from(tree, "safe_url.host_policy")
    assert "admit_with_reason" in _imported_names_from(tree, "safe_url.normalized_url")
    assert "scope_allows" in _imported_names_from(tree, "safe_url.scope_match")
    assert "load_robots_rules" in _imported_names_from(tree, "crawlutron.transport.robots")


def _host_egress_context_offenders(source: str) -> list[str]:
    """Every host_egress_reason call that fails to pass context=policy.context."""
    tree = ast.parse(source)
    calls = [
        node
        for node in ast.walk(tree)
        if isinstance(node, ast.Call)
        and isinstance(node.func, ast.Name)
        and node.func.id == "host_egress_reason"
    ]
    if not calls:
        return ["explain_core does not call host_egress_reason"]
    offenders: list[str] = []
    for call in calls:
        keywords = {keyword.arg: keyword.value for keyword in call.keywords if keyword.arg is not None}
        context = keywords.get("context")
        if context is None:
            offenders.append("host_egress_reason must pass context=policy.context")
        elif not (
            isinstance(context, ast.Attribute)
            and context.attr == "context"
            and isinstance(context.value, ast.Name)
            and context.value.id == "policy"
        ):
            offenders.append("host_egress_reason context must be policy.context")
    return offenders


def test_host_egress_reason_reads_the_policy_context():
    """Kills an egress check that ignores the policy's captured egress context."""
    assert _host_egress_context_offenders(read_file_text(_CORE)) == []
    missing = read_file_text(_CORE).replace(
        "host_egress_reason(normalized.host, context=policy.context)",
        "host_egress_reason(normalized.host)",
    )
    assert _host_egress_context_offenders(missing) == ["host_egress_reason must pass context=policy.context"]
    wrong = read_file_text(_CORE).replace("context=policy.context", "context=fresh_context", 1)
    assert "host_egress_reason context must be policy.context" in _host_egress_context_offenders(wrong)


def test_no_app_module_imports_admit_endpoint_internals():
    """Kills a second consumer reaching inside admit_endpoint instead of the shared core."""
    offenders: list[str] = []
    for path, tree in app_trees(exclude=frozenset()):
        names = _imported_names_from(tree, "crawlutron.service.admit_endpoint")
        stray = names - {"admit_url", "known_reasons"}
        if stray:
            offenders.append(f"{path}: {sorted(stray)}")
    assert offenders == []


def test_the_seam_detector_bites_on_planted_mutants():
    """Kills a detector that cannot distinguish a duplicated verdict from a clean door."""
    admit_good = "from crawlutron.admission.explain_core import admit_url\n"
    router_good = "from crawlutron.admission.explain_core import explain_url\n"
    assert _seam_offenders(admit_good, router_good) == []

    admit_mutant = admit_good + "async def _slot_for(*args, **kwargs):\n    return None\n"
    assert "defines verdict primitives" in " ".join(_seam_offenders(admit_mutant, router_good))

    router_mutant = "from crawlutron.service.admit_endpoint import admit_url\n"
    assert "does not import explain_core" in " ".join(_seam_offenders(admit_good, router_mutant))

    router_dup = (
        router_good
        + "from safe_url.host_policy import host_policy_reason\n"
        + "from crawlutron.service.admit_endpoint import admit_url\n"
    )
    offenders = _seam_offenders(admit_good, router_dup)
    assert any("verdict dependency" in item for item in offenders)
    assert any("imports admit_endpoint" in item for item in offenders)

    # Nested-def mutant: _slot_for hidden inside another function must still be
    # found by the all-depth walk; a tree.body-only detector would miss it.
    admit_nested = (
        admit_good
        + "def wrapper(*args, **kwargs):\n    async def _slot_for(*args, **kwargs):\n        return None\n"
    )
    assert "defines verdict primitives" in " ".join(_seam_offenders(admit_nested, router_good)), (
        "nested _slot_for must be found by the all-depth walk; tree.body-only detector misses it"
    )


def test_the_seam_detector_bites_on_safe_url_package_root_imports():
    """Kills mutant M-b (module lock reverted to the old host_policy/normalized_url pair)."""
    admit_good = "from crawlutron.admission.explain_core import admit_url\n"
    router_good = "from crawlutron.admission.explain_core import explain_url\n"
    cases = (
        ("admit_endpoint", "from safe_url import admit_with_reason\n", "safe_url"),
        ("explain_router", "from safe_url import host_policy_reason\n", "safe_url"),
        ("admit_endpoint", "import safe_url\n", "safe_url"),
        ("explain_router", "from safe_url.scope_match import scope_allows\n", "safe_url.scope_match"),
        (
            "admit_endpoint",
            "from safe_url.normalized_url import admit_with_reason\n",
            "safe_url.normalized_url",
        ),
    )
    for label, planted, module in cases:
        admit_src = admit_good + (planted if label == "admit_endpoint" else "")
        router_src = router_good + (planted if label == "explain_router" else "")
        assert _seam_offenders(admit_src, router_src) == [
            f"{label} imports verdict dependency directly: {module}"
        ]


def test_the_seam_detector_bites_on_duplicated_admit_and_scope_primitives():
    """Kills mutants M-a and M-c (dropping admit_with_reason or scope_allows from primitives)."""
    admit_good = "from crawlutron.admission.explain_core import admit_url\n"
    router_good = "from crawlutron.admission.explain_core import explain_url\n"
    for primitive in ("admit_with_reason", "scope_allows"):
        mutant = admit_good + f"def {primitive}(*args, **kwargs):\n    return None\n"
        assert _seam_offenders(mutant, router_good) == [
            f"admit_endpoint defines verdict primitives: ['{primitive}']"
        ]


def test_safe_url_surface_modules_derive_from_the_package_root():
    """Kills mutant M-d (hand-typed surface pair drifting from the package root)."""
    modules = _safe_url_surface_modules()
    assert {"safe_url", "safe_url.host_policy", "safe_url.normalized_url", "safe_url.scope_match"} <= modules
    assert "safe_url.safe_regex" in modules
