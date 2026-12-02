"""The suite imports shared test helpers only through the declared support surface. The private-import gate
(#476) keeps app/ honest; this gate keeps the suite itself honest: a ``test_*`` module's internals are
that test's own seam, and shared machinery lives on ``tests/_*.py`` / ``tests/invariants/_*.py``.
"""

from __future__ import annotations

import ast
import pathlib

from tests.chokepoint_paths import TESTS_DIR, relative_posix
from tests.chokepoint_walks import trees_under
from tests.invariants._shared import _private_from_import_names
from tests.rules import Registry, Rule

_TESTS_DIR = TESTS_DIR

#: Admitted cross-test-private reaches: module-private to its sibling; moving
#: would split an entangled pair. Reasons per site live in ADMITTED values.
ADMITTED: dict[str, str] = {
    "tests/api/test_caller_quota_port.py": (
        "_META/_body/_headers are MCP wire helpers entangled in test_mcp.py; "
        "sibling consumer, moving splits the pair."
    ),
    "tests/conftest.py": (
        "_LEDGER/_LEDGER_LOCK/_tracking_connect are the ledger module's own "
        "session state; conftest is its session-fixture consumer and sibling."
    ),
    "tests/invariants/test_doc_drift_contract.py": (
        "_live_documents depends on _markdown_documents and "
        "_DOC_REFERENCE_EXCLUSIONS in the same module; moving splits the derivation."
    ),
    "tests/invariants/test_ssrf_doc_symbols.py": (
        "_live_documents depends on _markdown_documents and "
        "_DOC_REFERENCE_EXCLUSIONS in test_doc_contracts.py; moving splits the derivation."
    ),
    "tests/mcp/test_mcp_caller_auth.py": (
        "_META/_body/_error_of/_mcp are MCP wire helpers entangled in test_mcp.py; sibling-only use."
    ),
    "tests/mcp/test_mcp_crawl_reads.py": (
        "_META/_body/_assert_complete_tool are MCP wire helpers entangled in test_mcp.py; sibling-only use."
    ),
    "tests/mcp/test_mcp_error_id.py": (
        "_PROTOCOL_VERSION/_body/_mcp/_member/_payload_dict are MCP wire helpers "
        "entangled in test_mcp.py; sibling-only use."
    ),
    "tests/mcp/test_mcp_failure_log_safety.py": (
        "_META/_PROTOCOL_VERSION are MCP wire helpers entangled in test_mcp.py; sibling-only use."
    ),
}


def _cross_test_private_names(tree: ast.Module, path: pathlib.Path) -> dict[str, int]:
    """``module.name -> lineno`` for private names imported from sibling test modules. A ``test_*`` module's
    internals are that test's own seam; a shared helper lives on the declared surface, so reaching into a
    sibling test module is the weld this rule refuses.
    """
    here = relative_posix(path) if path.is_absolute() else path.as_posix()
    return _private_from_import_names(
        tree,
        lambda module: module.startswith("tests") and module.rsplit(".", 1)[-1].startswith("test_"),
        here,
    )


def _cross_test_private_offenders(tree: ast.Module, path: pathlib.Path) -> list[str]:
    relative = relative_posix(path)
    return [
        f"{relative}:{lineno}: {key} is a private name in a sibling test module; move the "
        "helper to the declared support surface (tests/_*.py or tests/invariants/_*.py) "
        "and import it from there"
        for key, lineno in sorted(_cross_test_private_names(tree, path).items())
    ]


SUPPORT_SURFACE_LEDGER = Rule(
    name="the-suite-imports-shared-test-helpers-from-the-support-surface",
    find=_cross_test_private_offenders,
    summary=(
        "imports a private helper out of a sibling test module's internals; shared test "
        "machinery lives on the declared support surface (tests/_*.py, tests/factories/, "
        "tests/invariants/_*), so the import names that surface instead"
    ),
    scope=lambda *, exclude: trees_under(_TESTS_DIR),
    bite=lambda: (
        # The direct weld: one test module reaching another test module's helper.
        "from tests.invariants.test_registry import _property\n",
        # A package-qualified sibling is the same reach through a longer spelling.
        "from tests.api.test_store_offload import _ROOT\n",
    ),
    clean=lambda: (
        # The support surface is the whole point: same private spelling, declared home.
        "from tests.invariants._registry_machinery import _property\n",
        "from tests._ci_contract import _hook_blocks\n",
        # A non-test target is somebody else's rule.
        "from crawlutron.transport.scheduler import DomainScheduler\n",
        # A module-level test-module import without a private name is not a helper reach.
        "from tests import membership_gate\n",
    ),
    #: Skip set: admitted sites above; reasons live in ADMITTED values.
    skip=frozenset(ADMITTED),
)

SURFACE_RULES = Registry((SUPPORT_SURFACE_LEDGER,))


def test_support_surface_no_rule_violations():
    SURFACE_RULES.check_all_clean()
