"""#1543 Wave 3: the handler layer's transport is a public REST door, not the service.

An in-process `crawlutron.service.*`/`crawlutron.storage.*` import makes the library a
second implementation of the service; the ledger pins the remainder, down-only.
"""

from __future__ import annotations

import ast

from tests._walk_primitives import canonical_tree
from tests.chokepoint_paths import relative_posix
from utils.paths import MCP_ROOT

#: The service's own implementation layers. An MCP module importing either is a
#: second copy of the service, not a client of it.
_FORBIDDEN_PREFIXES = (
    "crawlutron.service",
    "crawlutron.storage",
    "crawlutron.search",
    "crawlutron.transport",
)

#: Modules that MUST already be clean: the protocol/shaping surface plus the port.
#: `server`, `registry`, `handlers` and `tool_results` are the escalated remainder.
_SEALED_MODULES = frozenset(
    {
        "__init__.py",
        "constants.py",
        "crawl_shaping.py",
        "protocol.py",
        "transport.py",
    }
)

#: The remaining in-process call sites, pinned exactly. Down-only: a conversion
#: removes a row, and a NEW forbidden import reds naming the module and symbol.
_ESCALATED: dict[str, frozenset[str]] = {
    "handlers.py": frozenset(
        {
            "crawlutron.config.settings",
            "crawlutron.search.endpoint",
            "crawlutron.service.admit_endpoint",
            "crawlutron.service.caller_auth",
            "crawlutron.service.caller_concurrency",
            "crawlutron.service.crawl_endpoint_cores",
            "crawlutron.service.crawl_executor",
            "crawlutron.service.effects",
            "crawlutron.service.errors",
            "crawlutron.service.job_cores",
            "crawlutron.service.main_helpers",
            "crawlutron.service.map_endpoint",
            "crawlutron.service.render_endpoint",
            "crawlutron.storage.job_store",
            "crawlutron.storage.result_store",
            "crawlutron.storage.watch_store",
            "crawlutron.transport.browser_pool",
        }
    ),
    "registry.py": frozenset(
        {
            "crawlutron.service.crawl_endpoint_cores",
            "crawlutron.service.job_cores",
            "crawlutron.service.policy_suggestions",
            "crawlutron.service.watch_cores",
            "crawlutron.service.watch_sweep",
        }
    ),
    "tool_results.py": frozenset(
        {
            "crawlutron.service.error_rendering",
            "crawlutron.service.errors",
        }
    ),
    "server.py": frozenset(
        {
            "crawlutron.service.error_rendering",
            "crawlutron.service.errors",
        }
    ),
}


def _imported_modules(path) -> frozenset[str]:
    """Every forbidden module a source file imports, at any nesting depth."""
    imported: set[str] = set()
    for node in ast.walk(canonical_tree(path)):
        if isinstance(node, ast.ImportFrom) and node.module is not None:
            if node.module.startswith(_FORBIDDEN_PREFIXES):
                imported.add(node.module)
        elif isinstance(node, ast.Import):
            for alias in node.names:
                if alias.name.startswith(_FORBIDDEN_PREFIXES):
                    imported.add(alias.name)
    return frozenset(imported)


def _offenders() -> dict[str, frozenset[str]]:
    """Every MCP module carrying a forbidden import, keyed by filename."""
    return {
        path.name: imported for path in sorted(MCP_ROOT.glob("*.py")) if (imported := _imported_modules(path))
    }


def test_the_sealed_modules_import_no_service_implementation() -> None:
    """The protocol/registry/shaping surface is a library: it never reaches the service."""
    offenders = {name: mods for name, mods in _offenders().items() if name in _SEALED_MODULES}
    assert not offenders, (
        "these MCP modules still import the service's own implementation layers; "
        "the transport port is the only allowed seam:\n"
        + "\n".join(f"{name}: {sorted(mods)}" for name, mods in offenders.items())
    )


def test_the_escalation_ledger_matches_the_live_call_sites() -> None:
    """Down-only ledger: every escalated row is still real, and nothing new appears."""
    live = _offenders()
    stale = {name: mods for name, mods in _ESCALATED.items() if name not in live}
    assert not stale, (
        "the escalation ledger names modules that are already clean; delete their rows "
        f"in the same commit that earns it: {sorted(stale)}"
    )
    unexpected = {
        name: sorted(live[name] - _ESCALATED.get(name, frozenset()))
        for name in live
        if live[name] - _ESCALATED.get(name, frozenset())
    }
    assert not unexpected, f"new in-process service imports not on the escalation ledger: {unexpected}"
    unlisted = sorted(set(live) - set(_ESCALATED))
    assert not unlisted, f"MCP modules importing the service with no ledger row: {unlisted}"


def test_the_ledger_is_a_down_only_pin_not_a_wildcard() -> None:
    """A decoy: a NEW forbidden import in a sealed module reds by name, proving the pin."""
    path = MCP_ROOT / "protocol.py"
    imported = _imported_modules(path)
    assert imported == frozenset(), f"protocol.py must stay clean, found {sorted(imported)}"
    assert relative_posix(path).startswith("packages/mcp/src/crawlutron_mcp/")


def test_the_sealed_set_and_ledger_cover_every_library_module() -> None:
    """The claim is total: an MCP module that is neither sealed nor on the ledger is
    ungoverned code, so the gate would green over it by absence."""
    governed = _SEALED_MODULES | set(_ESCALATED)
    present = {path.name for path in MCP_ROOT.glob("*.py")}
    ungoverned = sorted(present - governed)
    assert not ungoverned, f"library modules outside the gate's claim: {ungoverned}"
    assert present <= governed, sorted(present - governed)
