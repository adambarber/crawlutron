"""Render README's project-layout block from the uv workspace manifest.

The block is a claim about the tree; deriving it from the manifest means a new
member appears without a hand-edit, and the gate reds when README drifts.
"""

from __future__ import annotations

import pathlib
import sys

from scripts.doc_blocks import fenced_body, replace_fenced_body
from tests._walk_primitives import read_file_text, workspace_package_dirs
from tests.chokepoint_paths import REPO_ROOT
from utils.paths import import_roots

#: The document whose layout block this generator renders.
DOC = REPO_ROOT / "README.md"
HEADER = "## Project layout"
FENCE = "```"
#: The one line its compare mode prints when the document block is stale.
DRIFT_VERDICT = "project layout drifted from the workspace manifest"

#: Root-level entries (note each). Every top-level path that is not a uv member
#: appears here; set equality with the tree side is enforced by the layout doc test.
_ROOT_ENTRIES: tuple[tuple[str, str], ...] = (
    (".dockerignore", "paths excluded from the Docker build context"),
    (".gitattributes", "declares no attributes; points at the generated-docs renderer"),
    (".dockerseed", "alternate Docker image build entrypoint"),
    (".env.example", "template for local environment variables"),
    (".github/", "CI, CodeQL and the repo's own workflow gates"),
    (".gitignore", "paths excluded from git tracking"),
    (".gitleaksignore", "secret-scan allowlist for the gate"),
    (".jscpd.json", "code clone detector configuration"),
    (".pre-commit-config.yaml", "the gate chain every commit runs through scripts/gate_fanout"),
    (".python-version", "pinned Python interpreter for uv"),
    (".release-please-manifest.json", "release-please version manifest"),
    ("AGENTS.md.example", "agent operating conventions template"),
    ("CHANGELOG-legacy.md", "pre-release-please change history"),
    ("CHANGELOG.md", "release-please generated change history"),
    ("CODE_OF_CONDUCT.md", "contributor conduct covenant"),
    ("CONTRIBUTING.md", "how to contribute to the project"),
    ("codecov.yml", "coverage reporting configuration"),
    ("coverage-floors.json", "per-package coverage floors enforced by the gate"),
    ("docker-compose.dev.yml", "development local stack"),
    ("docker-compose.egress.yml", "egress-controlled local stack"),
    ("docker-compose.test.yml", "test-run local stack"),
    ("docker-compose.yml", "standalone local stack (loopback-only)"),
    ("docs/", "architecture reviews and reference material (docs/references/)"),
    ("FUNDING.md", "project funding and sponsorship links"),
    ("GOVERNANCE.md", "project governance and decision-making"),
    ("hardstand.toml", "hardstand workspace and gate configuration"),
    ("LICENSE", "project license text"),
    ("Makefile", "gates and convenience targets mirroring scripts/run-tests.sh"),
    ("mypy.ini", "static type checker configuration"),
    ("NOTICE", "third-party notices and attributions"),
    ("pyproject.toml", "workspace manifest: members, shared deps, uv.lock pins every pin"),
    ("pyrightconfig.json", "basedpyright type checker configuration"),
    ("pytest.ini", "pytest configuration and randomisation defaults"),
    ("README.md", "project overview and user-facing documentation"),
    ("release-please-config.json", "release-please release configuration"),
    ("scripts/", "gate implementations and release helpers"),
    ("SECURITY.md", "security policy and disclosure process"),
    ("SUPPORT.md", "support channels and getting help"),
    ("tests/", "behavior tests (real HTTP + real Camoufox, no mocks)"),
    ("utils", "shared path and test helper modules"),
    ("uv.lock", "frozen transitive dependency graph + hashes"),
    ("uvicorn-log-config.json", "uvicorn access/error logging configuration"),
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
    "apps/cli": "the crawlutron command line: thin HTTP client for the service",
    "apps/mcp": "the MCP app wheel: stdio server, client of the service",
    "apps/service": "the crawlutron-service entrypoint: how the service runs",
}


def _src_roots(member: str) -> tuple[str, ...]:
    """The member's shipped import roots, from the one manifest derivation in utils.paths."""
    roots = tuple(root for root in import_roots() if root.startswith(f"{member}/"))
    if not roots:
        raise AssertionError(f"{member} ships no ``src/`` import root in its wheel packages")
    return roots


def render_layout() -> str:
    """The layout block's text: every member's import roots, then the root entries."""
    rows: list[str] = [".  # repository root (clone of crawlutron)"]
    directories = workspace_package_dirs()
    for member in sorted(path for path in directories if path != "."):
        role = _ROLES.get(member, member.rsplit("/", 1)[-1])
        rows.extend(f"├── {root}/  # {role}" for root in _src_roots(member))
    for name, note in _ROOT_ENTRIES:
        if (REPO_ROOT / name).exists():
            glyph = "└──" if (name, note) == _ROOT_ENTRIES[-1] else "├──"
            rows.append(f"{glyph} {name}  # {note}")
    return "\n".join(rows)


def layout_block(document: str) -> str | None:
    """README's fenced layout block body (without the fence lines), or None when absent."""
    return fenced_body(document, HEADER, FENCE)


def render_into(document: str) -> str | None:
    """The document with its layout block replaced by the rendered layout."""
    return replace_fenced_body(document, HEADER, FENCE, render_layout())


def main(argv: list[str] | None = None, document: pathlib.Path | None = None) -> int:
    """Print the rendered block, or rewrite the document's block with ``--render``."""
    path = document or DOC
    text = read_file_text(path)
    rendered = render_layout()
    if "--render" in (argv or []):
        repaired = render_into(text)
        if repaired is None:
            print(f"{path.name}: {HEADER!r} block is missing")
            return 1
        if repaired != text:
            path.write_text(repaired, encoding="utf-8")
            print(f"rewrote {path.name}")
        else:
            print(f"{path.name} is already live")
        return 0
    print(rendered)
    if layout_block(text) != rendered:
        print(f"{path.name}: {DRIFT_VERDICT}")
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
