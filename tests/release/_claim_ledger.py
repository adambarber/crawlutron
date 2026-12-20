"""Mechanical claim ledger: every figure is derived from git or a read summary line."""

from __future__ import annotations

import ast
import hashlib
import json
from collections.abc import Sequence
from dataclasses import dataclass
from pathlib import Path

from scripts.git_files import run_git

_JSCPD_SOURCE = "scripts/_jscpd_ratchet.py"
_JSCPD_LEDGER = "scripts/_jscpd_ratchet.json"


@dataclass(frozen=True)
class NumstatRow:
    """One git diff numstat row; binary rows carry None counts."""

    path: str
    added: int | None
    deleted: int | None


@dataclass(frozen=True)
class FileFact:
    """One changed file's diff counts at head plus its head blob sha256 and line count."""

    path: str
    added: int | None
    deleted: int | None
    sha256: str | None
    lines: int | None


@dataclass(frozen=True)
class RatchetFacts:
    """The jscpd ceiling, ledger row sum and ledger-declared count at head."""

    ceiling: int
    ledger_sum: int
    declared: int


@dataclass(frozen=True)
class CommandSummary:
    """One final verification command and the exact summary line it printed."""

    command: str
    summary: str


def _git(root: Path, *args: str) -> bytes:
    output = run_git(*args, root=root)
    if output is None:
        raise ValueError(f"git {' '.join(args)} failed in {root}")
    return output


def head_sha(root: Path) -> str:
    """The full commit id at root's HEAD."""
    return _git(root, "rev-parse", "--verify", "HEAD").decode("utf-8").strip()


def base_sha(root: Path, base_ref: str) -> str:
    """The merge-base commit of HEAD and base_ref; a missing ref is refused."""
    output = run_git("merge-base", "HEAD", base_ref, root=root)
    if output is None:
        raise ValueError(f"cannot resolve merge-base of HEAD and {base_ref}")
    return output.decode("utf-8").strip()


def parse_numstat(text: str) -> tuple[NumstatRow, ...]:
    """Parse git --numstat output into sorted typed rows."""
    rows: list[NumstatRow] = []
    for line in text.splitlines():
        if not line.strip():
            continue
        parts = line.split("\t", 2)
        if len(parts) != 3:
            raise ValueError(f"malformed numstat row: {line!r}")
        added_raw, deleted_raw, path = parts
        added = None if added_raw == "-" else int(added_raw)
        deleted = None if deleted_raw == "-" else int(deleted_raw)
        rows.append(NumstatRow(path, added, deleted))
    return tuple(sorted(rows, key=lambda row: row.path))


def diff_rows(root: Path, base: str, head: str) -> tuple[NumstatRow, ...]:
    """Every changed path between base and head with its numstat counts."""
    return parse_numstat(_git(root, "diff", "--numstat", f"{base}..{head}").decode("utf-8"))


def _blob_at(root: Path, head: str, path: str) -> bytes | None:
    output = run_git("show", f"{head}:{path}", root=root)
    return output


def file_facts(root: Path, base: str, head: str) -> tuple[FileFact, ...]:
    """One fact row per changed file, anchored to the head commit blob."""
    facts: list[FileFact] = []
    for row in diff_rows(root, base, head):
        blob = _blob_at(root, head, row.path)
        if blob is None:
            facts.append(FileFact(row.path, row.added, row.deleted, None, None))
            continue
        digest = hashlib.sha256(blob).hexdigest()
        lines = len(blob.decode("utf-8").splitlines())
        facts.append(FileFact(row.path, row.added, row.deleted, digest, lines))
    return tuple(facts)


def _ratchet_ceiling(source: str) -> int:
    tree = ast.parse(source)
    for node in tree.body:
        if isinstance(node, ast.Assign):
            targets = [target for target in node.targets if isinstance(target, ast.Name)]
            if any(target.id == "RATCHET_CEILING" for target in targets):
                if isinstance(node.value, ast.Constant) and isinstance(node.value.value, int):
                    return node.value.value
        if (
            isinstance(node, ast.AnnAssign)
            and isinstance(node.target, ast.Name)
            and node.target.id == "RATCHET_CEILING"
            and isinstance(node.value, ast.Constant)
            and isinstance(node.value.value, int)
        ):
            return node.value.value
    raise ValueError("scripts/_jscpd_ratchet.py declares no integer RATCHET_CEILING")


def ratchet_facts(root: Path, head: str) -> RatchetFacts:
    """Read the jscpd ceiling and ledger sum from the head commit blobs."""
    source = run_git("show", f"{head}:{_JSCPD_SOURCE}", root=root)
    ledger_source = run_git("show", f"{head}:{_JSCPD_LEDGER}", root=root)
    if source is None or ledger_source is None:
        raise ValueError("head commit does not carry the jscpd ratchet files")
    ceiling = _ratchet_ceiling(source.decode("utf-8"))
    document = json.loads(ledger_source.decode("utf-8"))
    if not isinstance(document, dict):
        raise ValueError("scripts/_jscpd_ratchet.json is not an object")
    clones = document.get("clones")
    declared = document.get("count")
    if (
        not isinstance(clones, dict)
        or not all(isinstance(key, str) and isinstance(value, int) for key, value in clones.items())
        or not isinstance(declared, int)
    ):
        raise ValueError("scripts/_jscpd_ratchet.json has malformed clones/count")
    ledger_sum = sum(int(value) for value in clones.values())
    if declared != ledger_sum:
        raise ValueError("scripts/_jscpd_ratchet.json declared count disagrees with its rows")
    return RatchetFacts(ceiling, ledger_sum, declared)


def _cell(value: str) -> str:
    return value.replace("|", "\\|").replace("\n", " ")


def _delta(value: int | None) -> str:
    return "-" if value is None else str(value)


def _summary_commands(commands: Sequence[CommandSummary]) -> None:
    for item in commands:
        if not item.command.strip() or not item.summary.strip():
            raise ValueError("each final command row needs a non-empty command and summary line")


def render_claim_ledger(root: Path, base_ref: str, commands: Sequence[CommandSummary]) -> str:
    """Render the mechanical claim ledger markdown for root at its current head."""
    head = head_sha(root)
    base = base_sha(root, base_ref)
    facts = file_facts(root, base, head)
    ratchet = ratchet_facts(root, head)
    _summary_commands(commands)
    added = sum(row.added or 0 for row in facts)
    deleted = sum(row.deleted or 0 for row in facts)
    lines = [
        f"### Mechanical claim ledger (`{head}` vs `{base_ref}` at `{base}`)",
        "",
        f"- head: `{head}`",
        f"- base: `{base}` ({base_ref} merge-base)",
        f"- diff: {len(facts)} file(s), +{added} -{deleted}",
        f"- jscpd ratchet: ceiling {ratchet.ceiling}, ledger sum {ratchet.ledger_sum}, "
        f"declared {ratchet.declared}",
        "",
        "| File | + | - | sha256 | lines |",
        "|---|---|---|---|---|",
    ]
    for row in facts:
        digest = row.sha256 if row.sha256 is not None else "-"
        lines.append(
            f"| `{_cell(row.path)}` | {_delta(row.added)} | {_delta(row.deleted)} | "
            f"`{digest}` | {_delta(row.lines)} |"
        )
    lines.extend(["", "| Final command | Summary line |", "|---|---|"])
    for item in commands:
        lines.append(f"| `{_cell(item.command)}` | `{_cell(item.summary)}` |")
    return "\n".join(lines) + "\n"
