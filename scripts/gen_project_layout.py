"""Render README's project-layout block from the uv workspace manifest.

The block is a claim about the tree; deriving it from the manifest means a new
member appears without a hand-edit, and the gate reds when README drifts.
"""

from __future__ import annotations

from scripts.doc_blocks import fenced_body
from tests._walk_primitives import import_roots, workspace_package_dirs
from tests.chokepoint_paths import REPO_ROOT

HEADER = "## Project layout"
FENCE = "```"

#: Root-level entries, each with the note README carries for it.
_ROOT_ENTRIES: tuple[tuple[str, str], ...] = (
    ("docker-compose.yml", "standalone local stack (loopback-only)"),
    ("pyproject.toml", "workspace manifest: members, shared deps, uv.lock pins every pin"),
    ("uv.lock", "frozen transitive dependency graph + hashes"),
    ("Makefile", "gates and convenience targets mirroring scripts/run-tests.sh"),
    (".pre-commit-config.yaml", "the gate chain every commit runs through scripts/gate_fanout"),
    ("tests/", "behavior tests (real HTTP + real Camoufox, no mocks)"),
    ("docs/", "architecture reviews and reference material (docs/references/)"),
    ("scripts/", "gate implementations and release helpers"),
    (".github/workflows/", "CI, CodeQL and the repo's own workflow gates"),
)

#: Member roles, keyed by member path; a role states what the wheel is FOR.
_ROLES: dict[str, str] = {
    "packages/core": "core engine: admission kernel, models, transport, storage, service",
    "packages/crawlutron-admit": "resource-admission sensing (cgroup/RAM pressure)",
    "packages/extract": "bounded text shaping (no network, no storage)",
    "packages/mcp": "MCP protocol endpoint library",
    "packages/rest": "REST facade: FastAPI app + routers",
    "packages/safe-url": "URL admission, host policy, SSRF classification",
    "packages/sdk": "client SDK mirroring the REST wire surface",
    "apps/cli": "the crawl console script: thin HTTP client for the service",
    "apps/mcp": "the MCP app wheel: stdio server, client of the service",
    "apps/service": "the crawlutron-service entrypoint: how the service runs",
}


def _src_root(member: str) -> str:
    """The member's import root, as the one ``<member>/src/<name>`` path it ships."""
    roots = [root for root in import_roots() if root.startswith(f"{member}/src/")]
    if len(roots) != 1:
        raise ValueError(f"{member} ships {roots!r}; a member owns exactly one import root")
    return roots[0]


def render_layout() -> str:
    """The layout block's text: every member's import root, then the root entries."""
    rows: list[str] = [".  # repository root (clone of crawlutron)"]
    members = sorted(path for path in workspace_package_dirs() if path != ".")
    for member in members:
        role = _ROLES.get(member, member.rsplit("/", 1)[-1])
        rows.append(f"├── {_src_root(member)}/  # {role}")
    for name, note in _ROOT_ENTRIES:
        if (REPO_ROOT / name).exists():
            glyph = "└──" if (name, note) == _ROOT_ENTRIES[-1] else "├──"
            rows.append(f"{glyph} {name}  # {note}")
    return "\n".join(rows)


def layout_block(document: str) -> str:
    """README's fenced layout block body (without the fence lines)."""
    return fenced_body(document, HEADER, FENCE)


def main(argv: list[str] | None = None) -> int:
    """Print the rendered block (the gate compares it to README verbatim)."""
    del argv
    print(render_layout())
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
