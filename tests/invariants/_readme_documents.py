"""Tracked README/CONTRIBUTING roster (derived by filename) and the declared-needs table."""

from __future__ import annotations

import re
import shlex
from dataclasses import dataclass
from pathlib import PurePosixPath

from tests._walk_primitives import discovered_files
from tests.chokepoint_paths import REPO_ROOT

#: Derived, never hand-listed: a new README is covered the moment git tracks it.
README_GLOB = "*README.md"

#: Entry documents whose fenced shell commands are contract claims.
COMMAND_DOCUMENT_BASENAMES = frozenset({"README.md", "CONTRIBUTING.md"})

#: Exit codes a `live-service` command may answer with: served (0), or refused (3).
#: A usage error (2) is neither, which is how an unknown flag still reds.
_SERVED = frozenset({0, 3})

#: Kinds whose command this gate does not execute at all, only declares.
_UNRUNNABLE_KINDS = frozenset(
    {
        "docker",
        "network",
        "writes-tree",
        "interactive",
        "suite",
        "long-running",
        "external-service",
        "environment",
    }
)

#: The need kinds a row may claim; a typo is a red, so the table is checkable.
_NEED_KINDS = _UNRUNNABLE_KINDS | {"live-service"}

#: The fence languages a reader is meant to run, so they are claims about the tree.
_SHELL_LANGUAGES = frozenset({"sh", "bash", "shell", "zsh"})
_FENCE = re.compile(r"^```\s*([A-Za-z0-9+#_.-]*)\s*$")
_TRAILING_COMMENT = re.compile(r"\s+#.*$")
_ASSIGNMENT = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*=")


@dataclass(frozen=True)
class _Fence:
    """One fenced block: its info string, opening line, and numbered body."""

    language: str
    start: int
    body: tuple[tuple[int, str], ...]


@dataclass(frozen=True)
class _Command:
    """One fenced shell command, comment-stripped and continuation-joined."""

    document: str
    line: int
    text: str

    @property
    def at(self) -> str:
        """``document:line`` as a reader or a reviewer would cite it."""
        return f"{self.document}:{self.line}"

    @property
    def tokens(self) -> list[str]:
        """The shell words, split the way a shell would split them."""
        return shlex.split(self.text)

    @property
    def head(self) -> str:
        """The program the line runs, past any leading ``NAME=value`` assignment."""
        return next((token for token in self.tokens if not _ASSIGNMENT.match(token)), "")

    @property
    def args(self) -> list[str]:
        """Everything after the program name."""
        tokens = self.tokens
        index = next(i for i, token in enumerate(tokens) if not _ASSIGNMENT.match(token))
        return tokens[index + 1 :]


def _fences(text: str) -> list[_Fence]:
    """Every fenced block in a document, with 1-based line numbers, in order."""
    fences: list[_Fence] = []
    language: str | None = None
    start = 0
    body: list[tuple[int, str]] = []
    for number, raw in enumerate(text.splitlines(), start=1):
        opener = _FENCE.match(raw)
        if opener is not None:
            if language is None:
                language, start, body = opener.group(1), number, []
            else:
                fences.append(_Fence(language, start, tuple(body)))
                language = None
            continue
        if language is not None:
            body.append((number, raw))
    return fences


def _commands(document: str, text: str) -> list[_Command]:
    """Every shell command a document fences, comment-stripped and joined."""
    commands: list[_Command] = []
    for fence in _fences(text):
        if fence.language not in _SHELL_LANGUAGES:
            continue
        pending: list[str] = []
        first = 0
        for number, raw in fence.body:
            line = raw.strip()
            if not line or line.startswith("#"):
                continue
            if not pending:
                first = number
            pending.append(line[:-1].strip() if line.endswith("\\") else line)
            if not line.endswith("\\"):
                commands.append(_Command(document, first, _TRAILING_COMMENT.sub("", " ".join(pending))))
                pending = []
    return commands


@dataclass(frozen=True)
class _Needs:
    """One documented command's declared handling: the verdict it may exit with, or no verdict."""

    document: str
    command: str
    reason: str
    allowed: frozenset[int] | None = None

    @property
    def kind(self) -> str:
        """The need kind, the part of the reason before its colon."""
        return self.reason.partition(":")[0]


#: Every documented command this gate does not execute. A row naming no live
#: fenced command is a red, so the table cannot outlive the line it exempts.
_NEEDS_ENVIRONMENT: tuple[_Needs, ...] = (
    _Needs(
        "CONTRIBUTING.md",
        "git clone https://github.com/adambarber/crawlutron.git",
        "network: clones the repository from GitHub",
    ),
    _Needs(
        "CONTRIBUTING.md",
        "cd crawlutron",
        "environment: changes the reader's own shell working directory",
    ),
    _Needs(
        "CONTRIBUTING.md",
        "make install",
        "network: runs uv sync from the index, then installs both git hook stages",
    ),
    _Needs(
        "CONTRIBUTING.md",
        "uv sync --extra dev",
        "network: resolves and installs the workspace and dev toolchain",
    ),
    _Needs(
        "CONTRIBUTING.md",
        ".venv/bin/pre-commit install --hook-type pre-commit --hook-type commit-msg",
        "writes-tree: installs git hook scripts in the repository's .git/hooks",
    ),
    _Needs(
        "CONTRIBUTING.md",
        '.venv/bin/python -c "import crawlutron; print(crawlutron.__file__)"',
        "environment: verifies the reader's virtualenv imports this checkout",
    ),
    _Needs(
        "CONTRIBUTING.md",
        "./scripts/run-tests.sh",
        "suite: the gate chain's own test runner",
    ),
    _Needs(
        "CONTRIBUTING.md",
        "./scripts/run-tests.sh -o addopts="
        " tests/invariants/test_readme_port_contract.py::test_every_port_a_readme_states_is_the_service_port",
        "suite: runs one node id with collection scoped to its file",
    ),
    _Needs(
        "CONTRIBUTING.md",
        "./scripts/run-tests.sh -o addopts=",
        "suite: runs the whole suite including excluded markers",
    ),
    _Needs(
        "CONTRIBUTING.md",
        ".venv/bin/python scripts/e2e_verify.py",
        "external-service: drives a running service at the default address",
    ),
    _Needs(
        "CONTRIBUTING.md",
        ".venv/bin/python scripts/e2e_verify.py http://host:port https://example.org",
        "external-service: drives a supplied running service and target",
    ),
    _Needs(
        "README.md",
        "docker pull ghcr.io/adambarber/crawlutron:latest",
        "network: pulls an image from a registry",
    ),
    _Needs(
        "README.md",
        "docker run -d --name crawlutron -p 127.0.0.1:8765:8765 -e CRAWLUTRON_HOST=0.0.0.0"
        " ghcr.io/adambarber/crawlutron:latest",
        "docker: needs a docker daemon; the stub only checks the command line",
    ),
    _Needs(
        "README.md",
        "curl --retry-connrefused --retry 30 --retry-delay 1 -fsS http://127.0.0.1:8765/health > /dev/null",
        "external-service: a third-party binary polling a service that must already be running",
    ),
    _Needs(
        "README.md",
        "curl -sS -X POST http://127.0.0.1:8765/v1/crawl -H 'Content-Type: application/json'"
        ' -d \'{"url": "https://example.com/"}\'',
        "external-service: a third-party binary against a service that must already be running",
    ),
    _Needs("README.md", "pip install crawlutron-sdk", "network: resolves and installs a wheel"),
    _Needs(
        "packages/sdk/README.md",
        "pip install crawlutron-sdk",
        "network: resolves and installs a wheel",
    ),
    _Needs("README.md", "docker compose build crawlutron", "docker: needs a compose daemon"),
    _Needs("README.md", "docker compose up -d", "long-running: starts a container stack"),
    _Needs(
        "README.md",
        "PYTHONPATH=packages/core/src .venv/bin/python -m crawlutron.storage.migrations"
        " apply cache/crawler.db crawl_jobs",
        "writes-tree: applies migrations to the repository's own cache database",
    ),
    _Needs(
        "README.md",
        "PYTHONPATH=packages/core/src .venv/bin/python -m crawlutron.storage.migrations"
        " apply cache/crawler.db results",
        "writes-tree: applies migrations to the repository's own cache database",
    ),
    _Needs(
        "README.md",
        "$EDITOR packages/core/src/crawlutron/storage/migrations/manifest.py",
        "interactive: opens an editor",
    ),
    _Needs(
        "README.md",
        "$EDITOR packages/core/src/crawlutron/storage/migrations/0001_crawl_jobs_initial.py",
        "interactive: opens an editor",
    ),
    _Needs(
        "README.md",
        "PYTHONPATH=packages/core/src .venv/bin/python -m crawlutron.storage.migrations"
        " stamp cache/crawler.db crawl_jobs",
        "writes-tree: stamps the repository's own cache database",
    ),
    _Needs(
        "README.md",
        "PYTHONPATH=packages/core/src .venv/bin/python -m crawlutron.storage.migrations"
        " stamp cache/crawler.db results",
        "writes-tree: stamps the repository's own cache database",
    ),
    _Needs(
        "README.md",
        "PYTHONPATH=packages/core/src .venv/bin/python -m crawlutron.storage.migrations"
        " rollback cache/crawler.db crawl_jobs",
        "writes-tree: rolls back the repository's own cache database",
    ),
    _Needs(
        "README.md",
        "PYTHONPATH=packages/core/src .venv/bin/python -m crawlutron.storage.migrations"
        " rollback cache/crawler.db results",
        "writes-tree: rolls back the repository's own cache database",
    ),
    _Needs("README.md", "uv sync --extra dev", "network: resolves and installs the workspace"),
    _Needs("README.md", "make test", "suite: the gate chain's own test target"),
    _Needs("README.md", "uv run pytest -q", "suite: the suite this module already runs inside"),
    _Needs(
        "apps/cli/README.md",
        "crawlutron https://example.com",
        "live-service: forwards the URL to a running service",
        _SERVED,
    ),
    _Needs(
        "apps/cli/README.md",
        "crawlutron https://example.com --deep-crawl bfs",
        "live-service: forwards a recursive crawl to a running service",
        _SERVED,
    ),
    _Needs(
        "apps/cli/README.md",
        "crawlutron admit https://example.com",
        "live-service: forwards the URL to a running service's admit door",
        _SERVED,
    ),
    _Needs(
        "apps/mcp/README.md",
        "CRAWLUTRON_BASE_URL=http://127.0.0.1:8765 uvx --from crawlutron-mcp crawlutron-mcp",
        "network: uvx resolves and runs the published crawlutron-mcp package",
    ),
    _Needs(
        "apps/mcp/README.md",
        "uvx --from crawlutron-mcp crawlutron-mcp --base-url http://localhost:8765 --api-key KEY",
        "network: uvx resolves and runs the published crawlutron-mcp package",
    ),
    _Needs("apps/service/README.md", "crawlutron-service", "long-running: serves uvicorn"),
    _Needs(
        "apps/service/README.md",
        "crawlutron-service --reload --log-level debug",
        "long-running: serves uvicorn",
    ),
)


def readme_texts() -> dict[str, str]:
    """Every tracked README's text, keyed by repo-relative posix path."""
    found = discovered_files(REPO_ROOT, README_GLOB, include_content=True)
    return {path.relative_to(REPO_ROOT).as_posix(): text for path, text in found.items()}


def is_command_document(relative: str) -> bool:
    """Whether a repo-relative path names a README or contributing guide."""
    return PurePosixPath(relative).name in COMMAND_DOCUMENT_BASENAMES


def command_document_texts() -> dict[str, str]:
    """Every tracked command document's text, keyed by repo-relative posix path."""
    found = discovered_files(REPO_ROOT, "*.md", include_content=True)
    return {
        path.relative_to(REPO_ROOT).as_posix(): text
        for path, text in found.items()
        if is_command_document(path.relative_to(REPO_ROOT).as_posix())
    }
