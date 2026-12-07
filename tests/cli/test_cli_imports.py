"""Static import contracts for the CLI package: what it may and may not reach."""

from __future__ import annotations

import ast
import os

import crawlutron_cli
from tests._walk_primitives import discovered_files
from tests.chokepoint_paths import REPO_ROOT


def test_cli_package_has_no_admission_policy_or_ssrf_imports():
    """Contract pin: the CLI package imports no admission/SSRF/policy validation internals."""
    package = os.path.dirname(crawlutron_cli.__file__)
    forbidden = (
        "crawlutron.admission",
        "safe_url.host_policy",
        "safe_url.normalized_url",
        "crawlutron.safety",
        "validate_wire_policy",
    )
    # The one safety module every app tree must import: the canonical JSON door.
    permitted = ("crawlutron.safety.json_safe",)
    for root, _dirs, files in os.walk(package):
        for name in files:
            if not name.endswith(".py"):
                continue
            path = os.path.join(root, name)
            with open(path, encoding="utf-8") as handle:
                tree = ast.parse(handle.read())
            for node in ast.walk(tree):
                if isinstance(node, ast.ImportFrom):
                    allowed = node.module in permitted
                    assert (
                        allowed
                        or node.module is None
                        or not any(node.module.startswith(forbidden_mod) for forbidden_mod in forbidden)
                    ), f"{path} imports {node.module}"
                elif isinstance(node, ast.Import):
                    for alias in node.names:
                        allowed = alias.name in permitted
                        assert allowed or not any(
                            alias.name.startswith(forbidden_mod) for forbidden_mod in forbidden
                        ), f"{path} imports {alias.name}"


def test_cli_imports_no_crawlutron_mcp_symbol():
    """The CLI must not depend on the MCP package.

    Service bring-up (deployment.py) now lives in crawlutron.core, so the
    CLI's __main__ sources no crawlutron_mcp symbol at module scope.
    """
    sources = discovered_files(REPO_ROOT, "apps/cli/src/crawlutron_cli/__main__.py", include_content=True)
    assert len(sources) == 1, f"expected exactly one cli __main__, found {sorted(sources)}"
    (path, text) = next(iter(sources.items()))
    assert "crawlutron_mcp" not in text, f"{path} still references crawlutron_mcp"
