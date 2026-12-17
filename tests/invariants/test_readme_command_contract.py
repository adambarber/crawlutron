"""A README's fenced command is executed against a stub, or declared with a written reason.

A row in ``_NEEDS_ENVIRONMENT`` may not outlive the line it exempts, and every
runnable row states the exit verdict it expects, so an unknown flag still reds.
"""

from __future__ import annotations

import os
import re
import shlex
import subprocess
import sys
import tomllib
from dataclasses import dataclass
from functools import cache
from pathlib import Path

import pytest

from tests._subprocess_helpers import run_cmd
from tests._walk_primitives import discovered_files, member_src_roots
from tests.chokepoint_paths import REPO_ROOT
from tests.invariants._readme_documents import readme_texts

_SCRIPTS_GLOB = "*pyproject.toml"

#: The fence languages a reader is meant to run, so they are claims about the tree.
_SHELL_LANGUAGES = frozenset({"sh", "bash", "shell", "zsh"})
_FENCE = re.compile(r"^```\s*([A-Za-z0-9+#_.-]*)\s*$")
_TRAILING_COMMENT = re.compile(r"\s+#.*$")
_ASSIGNMENT = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*=")

#: One execution's hard ceiling; a documented command that hangs is a defect, not a wait.
_EXECUTION_TIMEOUT = 60

#: What the PATH stubs answer: success. The gate proves the command LINE, not docker.
_STUB = "#!/bin/sh\nexit 0\n"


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


#: Exit codes a `live-service` command may answer with: served (0), or refused (3).
#: A usage error (2) is neither, which is how an unknown flag still reds.
_SERVED = frozenset({0, 3})

#: Kinds whose command this gate does not execute at all, only declares.
_UNRUNNABLE_KINDS = frozenset(
    {"docker", "network", "writes-tree", "interactive", "suite", "long-running", "external-service"}
)

#: The need kinds a row may claim; a typo is a red, so the table is checkable.
_NEED_KINDS = _UNRUNNABLE_KINDS | {"live-service"}

#: Every documented command this gate does not execute. A row naming no live
#: fenced command is a red, so the table cannot outlive the line it exempts.
_NEEDS_ENVIRONMENT: tuple[_Needs, ...] = (
    _Needs(
        "README.md",
        "docker pull ghcr.io/adambarber/crawlutron:latest",
        "network: pulls an image from a registry",
    ),
    _Needs(
        "README.md",
        "docker run -d --name crawlutron -p 8765:8765 -e CRAWLUTRON_HOST=0.0.0.0"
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


def _repo_scripts() -> dict[str, str]:
    """Every console script a workspace member declares, as ``name -> 'module:attr'``."""
    scripts: dict[str, str] = {}
    found = discovered_files(REPO_ROOT, _SCRIPTS_GLOB, include_content=True)
    for text in found.values():
        for name, target in tomllib.loads(text).get("project", {}).get("scripts", {}).items():
            assert scripts.setdefault(name, target) == target, f"two members declare {name!r}"
    return scripts


def _stub_environment(scratch: Path) -> dict[str, str]:
    """A child environment with stub ``docker``/``curl`` on PATH and no ambient knobs."""
    stubs = scratch / "stubs"
    stubs.mkdir(parents=True, exist_ok=True)
    for name in ("docker", "curl"):
        stub = stubs / name
        stub.write_text(_STUB, encoding="utf-8")
        stub.chmod(0o755)
    return {
        "PATH": os.pathsep.join((str(stubs), "/usr/bin", "/bin")),
        "HOME": str(scratch),
        "TMPDIR": str(scratch),
        "PYTHONPATH": os.pathsep.join(str(root) for root in member_src_roots()),
        # A dead loopback port makes any unplanned HTTP attempt local and instant.
        "CRAWLUTRON_BASE_URL": "http://127.0.0.1:1",
        "PYTHONWARNINGS": "ignore",
    }


def _run(target: str, args: list[str], scratch: Path) -> tuple[int, str]:
    """Execute one documented console-script command in this interpreter, bounded."""
    return _cached_run(target, tuple(args), str(scratch))


@pytest.fixture(scope="session")
def _scratch(tmp_path_factory: pytest.TempPathFactory) -> Path:
    """One scratch directory per session, so a command's verdict is computed once.

    The verdict depends on the command and the tree, never on the directory, so
    a per-test ``tmp_path`` made five tests repeat the same six subprocess runs.
    """
    return tmp_path_factory.mktemp("readme-commands")


@cache
def _cached_run(target: str, args: tuple[str, ...], scratch: str) -> tuple[int, str]:
    """One command's verdict, executed once per session however many tests ask.

    The verdict is a pure function of the command and the tree, so five tests
    re-running the same six commands measured the same seconds four extra times.
    """
    module, _, attribute = target.partition(":")
    program = f"import sys; from {module} import {attribute}; sys.exit({attribute}(sys.argv[1:]))"
    try:
        run_cmd(
            [sys.executable, "-c", program, *args],
            env=_stub_environment(Path(scratch)),
            timeout=_EXECUTION_TIMEOUT,
            input="",
            check=True,
        )
    except subprocess.CalledProcessError as failed:
        return int(failed.returncode), str(failed.stderr)
    except subprocess.TimeoutExpired:
        return -1, f"still running after {_EXECUTION_TIMEOUT}s"
    return 0, ""


def _verdict(code: int, stderr: str) -> str:
    """Name the failure kind from the child's own output, never the exit code alone."""
    detail = next((line.strip() for line in stderr.splitlines() if line.strip()), "")
    kind = "usage refusal" if "usage:" in stderr else f"exit {code}"
    return f"{kind}: {detail[:200]}" if detail else f"{kind} with no diagnostic"


def _command_offenders(
    command: _Command, scripts: dict[str, str], declared: dict[tuple[str, str], _Needs], scratch: Path
) -> list[str]:
    """One command's verdict: declared unrun, executed within its verdict, or an offender."""
    row = declared.get((command.document, command.text))
    if row is not None:
        if row.allowed is None:
            return []
        expected = row.allowed
    else:
        expected = frozenset({0})
    target = scripts.get(command.head)
    if target is None:
        return [f"{command.at}: {command.head!r} is not a workspace console script and no row declares why"]
    code, stderr = _run(target, command.args, scratch)
    if code in expected:
        return []
    return [f"{command.at}: {_verdict(code, stderr)}; expected exit {sorted(expected)}"]


def _row_offenders(row: _Needs, live: set[tuple[str, str]]) -> list[str]:
    """One table row's own consistency: it names a live line and claims a kind that fits."""
    if (row.document, row.command) not in live:
        return [f"{row.document}: skip row names no live fenced command: {row.command!r}"]
    if row.kind not in _NEED_KINDS:
        return [f"{row.document}: skip row claims undeclared need kind: {row.reason!r}"]
    if row.allowed is None and row.kind not in _UNRUNNABLE_KINDS:
        return [f"{row.document}: {row.kind!r} row declares no expected exit: {row.command!r}"]
    if row.allowed is not None and row.kind in _UNRUNNABLE_KINDS:
        return [f"{row.document}: {row.kind!r} row claims an exit verdict: {row.command!r}"]
    return []


def _offenders(
    scratch: Path,
    *,
    documents: dict[str, str] | None = None,
    declared: tuple[_Needs, ...] = _NEEDS_ENVIRONMENT,
) -> list[str]:
    """Every README command not executed within its verdict, and every row that drifted."""
    texts = readme_texts() if documents is None else documents
    scripts = _repo_scripts()
    index = {(row.document, row.command): row for row in declared}
    live = {
        (command.document, command.text) for doc, text in texts.items() for command in _commands(doc, text)
    }
    offenders: list[str] = []
    for document, text in sorted(texts.items()):
        for command in _commands(document, text):
            offenders.extend(_command_offenders(command, scripts, index, scratch))
    for row in declared:
        offenders.extend(_row_offenders(row, live))
    return offenders


def test_every_fenced_command_is_executed_or_declared(_scratch: Path) -> None:
    assert not (failures := _offenders(_scratch)), "\n".join(failures)


def test_an_unknown_subcommand_reds_with_its_readme_line(_scratch: Path) -> None:
    """The `crawlutron down` shape: a documented subcommand the CLI never had."""
    documents = readme_texts()
    documents["apps/cli/README.md"] = documents["apps/cli/README.md"].replace(
        "crawlutron https://example.com", "crawlutron down", 1
    )
    failures = _offenders(_scratch, documents=documents)
    assert any(failure.startswith("apps/cli/README.md:8:") for failure in failures), failures


def test_a_command_that_exits_non_zero_reds_with_its_readme_line(_scratch: Path) -> None:
    """A real script refusing the documented flags is still a red."""
    documents = readme_texts()
    documents["apps/cli/README.md"] = documents["apps/cli/README.md"].replace("--tag TAG", "--tag latest", 1)
    failures = _offenders(_scratch, documents=documents)
    assert any(
        failure.startswith("apps/cli/README.md:10:") and "exit 2" in failure for failure in failures
    ), failures


def test_a_command_that_is_not_a_script_reds(_scratch: Path) -> None:
    documents = {"fake/README.md": "```sh\nbogus-tool --flag\n```\n"}
    assert _offenders(_scratch, documents=documents, declared=())[0].startswith("fake/README.md:2:")


def test_a_declared_row_names_a_live_line_and_a_matching_kind() -> None:
    live = {
        (command.document, command.text)
        for doc, text in readme_texts().items()
        for command in _commands(doc, text)
    }
    assert [row for row in _NEEDS_ENVIRONMENT if _row_offenders(row, live)] == []


def test_a_stale_skip_row_reds(_scratch: Path) -> None:
    """The `_UNPINNED` shape: an exemption that outlived the line it exempted."""
    stale = _Needs(
        "apps/cli/README.md", "crawlutron down", "live-service: the subcommand was removed", _SERVED
    )
    failures = _offenders(_scratch, declared=_NEEDS_ENVIRONMENT + (stale,))
    assert any(
        "crawlutron down" in failure and "names no live fenced command" in failure for failure in failures
    ), failures


def test_a_live_service_row_that_declares_no_verdict_reds() -> None:
    """A runnable kind may not opt out by omission: `live-service` must say what it expects."""
    quiet = _Needs("apps/cli/README.md", "crawlutron https://example.com", "live-service: forwards the URL")
    declarations = tuple(
        row for row in _NEEDS_ENVIRONMENT if row.command != "crawlutron https://example.com"
    ) + (quiet,)
    live = {(row.document, row.command) for row in declarations}
    assert [
        failure
        for row in declarations
        for failure in _row_offenders(row, live)
        if "declares no expected exit" in failure
    ], "a live-service row with no verdict must red"


def test_an_unrunnable_kind_may_not_claim_an_exit_verdict() -> None:
    """Docker cannot be proven by a stub, so a docker row claiming a verdict is a lie."""
    row = _Needs("README.md", "docker compose up -d", "docker: needs a compose daemon", _SERVED)
    assert _row_offenders(row, {(row.document, row.command)}) == [
        f"README.md: 'docker' row claims an exit verdict: {row.command!r}"
    ]


def test_no_readme_states_a_console_command_no_member_ships() -> None:
    """`crawlutron serve` was documented and never shipped (#1755); the absence is the claim."""
    assert "crawlutron serve" not in _repo_scripts(), (
        "a member now ships the banned name; re-derive this gate"
    )
    offenders = [document for document, text in readme_texts().items() if "crawlutron serve" in text]
    assert not offenders, f"README states a command no member ships: {offenders}"


def test_every_declared_row_is_unique_and_states_a_known_need() -> None:
    keys = [(row.document, row.command) for row in _NEEDS_ENVIRONMENT]
    assert len(keys) == len(set(keys))
    assert [row for row in _NEEDS_ENVIRONMENT if row.kind not in _NEED_KINDS] == []
