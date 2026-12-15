"""Classify every tracked markdown document: one ledger row each, or the gate names it.

The ledger is the gate's only input, and its summary line is derived from the tree and
the rows; ``--render`` rewrites that line and leaves every hand-written row alone.
"""

from __future__ import annotations

import pathlib
import tomllib
from collections.abc import Mapping

from scripts.generated_document import compare_or_render
from scripts.site.declarations import declaration
from scripts.site.entry import run_as_program
from scripts.walk_primitives import discovered_files, read_file_text
from utils.paths import REPO_ROOT
from utils.site_model import MALFORMED, LedgerRefusal

LEDGER = "docs/retirement-ledger.toml"
DOC = REPO_ROOT / LEDGER
DOCUMENT_GLOB = "*.md"
STATUSES = frozenset({"published", "internal"})
UNCLASSIFIED = "unclassified"
EMPTY_LEDGER = "the ledger declares no rows"
MISSING_LEDGER = "no ledger to repair"
MALFORMED_ROW = "a ledger row is not a table with a path"
DRIFT_VERDICT = "the ledger names a document the tree does not hold"
STALE_COUNT = "the ledger's summary line disagrees with the tree it describes"
DUPLICATE_ROW = "the ledger declares one document twice"
UNKNOWN_STATUS = "a ledger row declares a status the ledger does not know"
UNKNOWN_FIELD = "a ledger row declares an unknown key"
DRIFTED_VERDICT_HINT = (
    f"`{UNCLASSIFIED}` means the document has no row; add one to `{LEDGER}` with "
    "status 'published' or 'internal'."
)
_RENDER_VERB = "--render"

#: The ledger's authored preamble. `# ` lines are TOML comments, so the prose and the derived
#: summary line may sit together above the rows without changing what the file parses as.
HEADER = (
    "# The documentation retirement ledger.",
    "#",
    "# Every git-tracked markdown document in this repository has exactly one row here. The gate",
    "# (`scripts/site/placement.py`) derives the document set from the tree and reads this file; a",
    f"# document without a row is the red named `{UNCLASSIFIED}`, and a row whose document has been",
    "# deleted is a red that names the vanished path.",
    "#",
    "# `status` describes the document's audience, not its address:",
    "#",
    "# - `published` — written for people using crawlutron: the front page, the package and app",
    "#   READMEs, the security and contribution policies, the architecture and testing references.",
    "#   The documentation site will draw on these; the row does not publish anything on its own.",
    "#   The site's published root is `site/`, and the registry — not this file — is what admits a",
    "#   page to it.",
    "# - `internal` — a process record: review history, gate bookkeeping, design deliberation,",
    "#   workflow configuration, issue and pull-request templates. Kept in the repository for the",
    "#   people maintaining it.",
    "#",
    "# A new document lands with its row in the same commit. A row whose document is gone is a red,",
    "# so retiring a document means deleting its row in the same commit that deletes the file.",
)
DECLARATION = declaration("scripts.site.placement")


def tracked_documents(root: pathlib.Path = REPO_ROOT) -> tuple[str, ...]:
    """Every git-tracked markdown document, by repo-relative path. There is no exclusion to add."""
    found = (path.relative_to(root).as_posix() for path in discovered_files(root, DOCUMENT_GLOB))
    return tuple(sorted(found))


def rows(root: pathlib.Path = REPO_ROOT) -> tuple[dict[str, str], ...]:
    """Every validated ledger row, in file order."""
    return _read_rows(root / LEDGER)


def _parse(path: pathlib.Path) -> Mapping[str, object]:
    """The ledger's TOML, with a missing file or syntax error reported as a verdict."""
    if not path.is_file():
        raise LedgerRefusal(
            MISSING_LEDGER,
            f"{LEDGER}: {MISSING_LEDGER}; add one [[document]] row per tracked markdown file",
        )
    try:
        return tomllib.loads(read_file_text(path))
    except tomllib.TOMLDecodeError as broken:
        raise LedgerRefusal(MALFORMED, f"{LEDGER}: {broken}") from broken


def _read_rows(path: pathlib.Path) -> tuple[dict[str, str], ...]:
    """Every validated row of the ledger at ``path``; a row is refused, never guessed."""
    raw = _parse(path)
    declared = raw.get("document")
    if not isinstance(declared, list) or not declared:
        raise LedgerRefusal(EMPTY_LEDGER, f"{LEDGER}: add a [[document]] row for each tracked markdown file")
    resolved: list[dict[str, str]] = []
    for index, item in enumerate(declared, start=1):
        where = f"{LEDGER} row {index}"
        if not isinstance(item, Mapping):
            raise LedgerRefusal(MALFORMED_ROW, f"{where}: a row must be a table")
        unknown = sorted(set(item) - {"path", "status"})
        if unknown:
            raise LedgerRefusal(UNKNOWN_FIELD, f"{where}: remove unknown key(s) {unknown}")
        cited = item.get("path")
        status = item.get("status")
        if not isinstance(cited, str) or not cited.strip():
            raise LedgerRefusal(MALFORMED_ROW, f"{where}: path must be a non-empty string")
        if status not in STATUSES:
            raise LedgerRefusal(UNKNOWN_STATUS, f"{where}: {cited} must use one of {sorted(STATUSES)}")
        resolved.append({"path": cited, "status": str(status)})
    return tuple(resolved)


def summary_line(root: pathlib.Path = REPO_ROOT, *, ledger: pathlib.Path | None = None) -> str:
    """The one-line census the ledger owes its reader, counted from the tree and the rows."""
    declared = _read_rows(ledger) if ledger is not None else rows(root)
    published = sum(1 for row in declared if row["status"] == "published")
    return (
        f"# {len(tracked_documents(root))} tracked markdown documents: "
        f"{published} published, {len(declared) - published} internal."
    )


def render_for(ledger: pathlib.Path, root: pathlib.Path | None = None) -> str:
    """The whole ledger at ``ledger``: authored preamble, derived summary line, rows unchanged."""
    base = ledger.parent.parent if root is None else root
    declared = _read_rows(ledger)
    body = "".join(
        f'[[document]]\npath = "{row["path"]}"\nstatus = "{row["status"]}"\n\n' for row in declared
    )
    summary = summary_line(base, ledger=ledger)
    return "\n".join((f"# {DECLARATION}", *HEADER, summary)) + "\n\n" + body.rstrip("\n") + "\n"


def render(root: pathlib.Path | None = None) -> str:
    """The whole ledger at its canonical path, for the repository at ``root``."""
    base = REPO_ROOT if root is None else root
    return render_for(base / LEDGER, base)


def placement_offenders(root: pathlib.Path = REPO_ROOT) -> list[str]:
    """Every unclassified document, every row without a document, and every contradiction."""
    tracked = set(tracked_documents(root))
    declared = rows(root)
    offenders: list[str] = []
    seen: set[str] = set()
    for row in declared:
        path = row["path"]
        if path in seen:
            offenders.append(f"{path}: {DUPLICATE_ROW}")
        seen.add(path)
        if path not in tracked:
            offenders.append(f"{path}: {DRIFT_VERDICT}")
    offenders.extend(f"{path}: {UNCLASSIFIED} — {DRIFTED_VERDICT_HINT}" for path in sorted(tracked - seen))
    committed = read_file_text(root / LEDGER)
    if committed != render(root):
        offenders.append(
            f"{LEDGER}: {STALE_COUNT}; rewrite it with `python -m scripts.site.placement {_RENDER_VERB}`"
        )
    return offenders


def _repo_of(ledger: pathlib.Path) -> pathlib.Path:
    """The repo whose tree this ledger describes: its own when it is a work tree, else ours."""
    candidate = ledger.parent.parent
    return candidate if (candidate / ".git").exists() else REPO_ROOT


def main(argv: list[str], document: pathlib.Path | None = None) -> int:
    """Audit the repository, or compare/rewrite one ledger handed in as a document."""
    path = document or REPO_ROOT / LEDGER
    try:
        if document is not None or _RENDER_VERB in argv:
            generated = render_for(path, _repo_of(path))
            return compare_or_render([*argv], path=path, generated=generated, verdict=DRIFT_VERDICT)
        offenders = placement_offenders()
    except LedgerRefusal as refusal:
        print(f"{LEDGER}: {refusal}")
        return 2
    if offenders:
        print("\n".join(offenders))
        return 1
    print(f"every tracked markdown document has one {LEDGER} row")
    return 0


run_as_program(globals())
