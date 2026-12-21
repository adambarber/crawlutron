"""Feature #781 surface ratchet rows for the explain doors and shared verdict seam."""

from __future__ import annotations

# Values are (declared public symbols, executable entry points).
EXPLAIN_OWNER_SURFACE_RATCHET = {
    # #781: the one admission-verdict seam shared by admit and explain.
    "packages/core/src/crawlutron/admission/explain_core.py": (3, 3),
    # #781: prospective and retrospective explain routes.
    "packages/rest/src/crawlutron_rest/api/explain_router.py": (3, 2),
    # #781: owner-scoped retrospective explain projection.
    "packages/core/src/crawlutron/service/explain_run.py": (1, 1),
    # #781: MCP explain doors.
    "packages/mcp/src/crawlutron_mcp/explain_doors.py": (2, 2),
}

__all__ = ["EXPLAIN_OWNER_SURFACE_RATCHET"]
