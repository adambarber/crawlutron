"""The arch-review gate's runner and its verbatim board fixtures.

Every fixture here is copied from a live issue body, so the two gate suites assert
against real review shapes rather than invented ones.
"""

from __future__ import annotations

import json
import os
import subprocess
import sys
from collections.abc import Callable
from pathlib import Path

from scripts.executables import BASH, require_executable
from tests._gate_script_harness import gate_env
from tests._subprocess_helpers import run_cmd
from tests._walk_primitives import read_file_text
from utils.paths import REPO_ROOT

SCRIPT = REPO_ROOT / "scripts" / "ticket_arch_review.sh"
PYTHON_SCRIPT = REPO_ROOT / "scripts" / "ticket_arch_review.py"
ISSUE = "2009"
PROJECTION = "body,comments"

# Verbatim from #2014: the review is a level-3 heading whose labels are plain bullets.
TICKET_2014_REVIEW = (
    "### Architecture review\n"
    "- Reach: tests/invariants/test_no_unmediated_lifecycle.py only (detector + its pin), plus "
    "tests/invariants/_shared.py / _registry_machinery.py reuse points read-only. No production code "
    "changes.\n"
    "- Design: resolve each call to its DEFINING module using the existing composition: "
    "tests/invariants/_shared.py _module_definition_index (306-341) keyed by _module_name (256-269), "
    "composed with tests/_walk_resolution.py resolved_call_name exactly as "
    "tests/invariants/_registry_machinery.py:112 already does. Count a call whose definition lives "
    "in a _DOOR_PATH file when the caller is not door-listed. Known limits to handle or state: "
    "_module_definition_index never indexes ImportFrom, so re-exports (job_runner.cancel_job_task at "
    "job_runner.py:32) need a chase or an explicit stated hole; relative imports drop node.level in "
    "_import_bindings (tests/_walk_resolution.py:199-203); ambiguity skip at "
    "_registry_machinery.py:113 (len != 1: continue) must not silently excuse a duplicate-named "
    "decoy.\n"
    "- Walk-past: (1) re-export call job_cores.py:180 shape must RED; (2) foreign same-leaf method "
    "(bound.is_running()) must stay QUIET; (3) alias c = job_lifecycle.cancel_job_task; c(jid) must "
    'RED; (4) getattr(job_lifecycle, "cancel_job_task")(jid) — hole stated in the rule summary, '
    "never silent-green; (5) test-double method QUIET. Counts are RULE-PINNED: the ticket's earlier "
    '"3 hidden / +4" figures reproduced under NO rule tried (any-door-function rule: removable ~37; '
    "cancel-only subset with re-export chase: load_bearing 3 / removable 17; without chase: 2/4) — "
    "the fix pins ONE rule, runs it, and the ratchet takes the measured number.\n"
    ""
)

TICKET_1990_REVIEW = (
    "## Architectural review\n"
    "- **Reach:** `packages/extract` only. `_extract.py:485-489` already owns the never-raises "
    "boundary; the PDF and form-state fixes stay inside their own pass modules. No public signature "
    "changes.\n"
    "- **Design choice:** bytes end-to-end where an encoding is declared; one handler point per tag "
    "direction; one cap door per flag; BOM tables ordered by length rather than by convenience. Each "
    "replaces a duplicated decision with a single one.\n"
    "- **Walk-past:** each item's mutant is the reverting edit named above; the guard mutants are "
    "the enumerated readers.\n"
    ""
)

# Verbatim from #1463: the census-dominant shape, bold label sentences rather than bullets.
TICKET_1463_REVIEW = (
    "## Architectural review\n"
    "\n"
    "**Reach.** pinned_dns public surface, browser-target tests, export/surface ratchet. Do not remove the "
    "proxy's genuine fresh-resolution functions or any caller-used pinned_dns behavior.\n"
    "\n"
    "**Design choice.** Delete the obsolete helper pair and their test-only scaffolding after the S5 "
    "logical-request refactor lands. Surviving browser tests must assert the real "
    "resolve_browser_target/proxy behavior, not monkeypatch a production-dead helper. Public-surface "
    "counts move DOWN in the same commit.\n"
    "\n"
    "**Walk-past.** Enumerate every production and test reference before removal; name the surviving "
    "behavioral owner for any deleted test. Reinsert a call to the deleted helper in a scratch copy and "
    "prove collection fails naming the obsolete import; restore and run the real browser/proxy behavior "
    "tests green.\n"
    ""
)

LEGACY_1538_REVIEW = (
    "## Architectural review\n"
    "\n"
    "Reach: one helper, one test file. Design: validate-and-rebuild at the cache door, not per call "
    "site or manual `/tmp` deletion. Walk-past: planted stale probe + mutation proof. PASS.\n"
    "\n"
    "Source: commit-gate failure 2026-11-28, parent root-caused from live tree.\n"
    ""
)

HEADED_REVIEW = (
    "## Architecture review\n"
    "\n"
    "### Reach\n"
    "Only the frontier key derivation.\n"
    "\n"
    "### Design\n"
    "Reuse NormalizedUrl as the single admission door.\n"
    "\n"
    "### Walk-past\n"
    "Revert the key derivation and watch the duplicate test red.\n"
    ""
)

BOLD_HEADING_REVIEW = (
    "## Architecture review\n"
    "\n"
    "### **Reach:**\n"
    "One module.\n"
    "\n"
    "### Design:\n"
    "One door.\n"
    "\n"
    "### Walk-past\n"
    "One revert.\n"
    ""
)

KEYWORD_PROSE = (
    "The sitemap fan-out reads the frontier key.\n"
    "\n"
    "Why: a duplicate URL costs an extra fetch.\n"
    "Fix: derive the key from the normalized URL.\n"
    "Root cause: the key ignored the fragment.\n"
    ""
)

PROSE_INSIDE_SECTION = (
    "## Architecture review\n"
    "\n"
    "Reach, design and walk-past are all described below in prose form.\n"
    "\n"
    "The design reuses the existing key door, and the reach is one module.\n"
    ""
)

SAME_LEVEL_LABEL = (
    "## Architecture review\n"
    "\n"
    "### Reach\n"
    "Only the frontier key derivation.\n"
    "\n"
    "## Design\n"
    "Reuse NormalizedUrl as the single admission door.\n"
    "\n"
    "### Walk-past\n"
    "Revert the key derivation and watch the duplicate test red.\n"
    ""
)

UNCLOSED_FENCE_LABELS = (
    "## Architecture review\n"
    "\n"
    "### Reach\n"
    "Only the frontier key derivation.\n"
    "\n"
    "```\n"
    "### Design\n"
    "\n"
    "### Walk-past\n"
    ""
)

STAR_BULLETS = (
    "## Architecture review\n\n* Reach: one module.\n* Design: one door.\n+ Walk-past: one revert.\n"
)

#: Reach is only NAMED by a heading that enumerates the labels, so it is never labelled.
ENUMERATION_HEADING = (
    "## Architecture review\n"
    "\n"
    "### Reach and design are below\n"
    "\n"
    "### Design\n"
    "One door.\n"
    "\n"
    "### Walk-past\n"
    "One revert.\n"
    ""
)

#: ``Walk-past`` canonicalises to one token, so a heading naming it second enumerates too.
WALKPAST_ENUMERATION_HEADING = "## Architecture review\n\n### Reach walk-past\n\n### Design\nOne door.\n"

#: Four leading spaces make a markdown code block, so these bullets are an example, not labels.
INDENTED_CODE_BLOCK = (
    "## Architecture review\n"
    "\n"
    "    - Reach: one module.\n"
    "    - Design: one door.\n"
    "    - Walk-past: one revert.\n"
    ""
)

#: A list may nest a few spaces deep and still be a list; only four spaces start a code block.
SHALLOW_INDENT_BULLETS = (
    "## Architecture review\n\n - Reach: one module.\n  - Design: one door.\n   - Walk-past: one revert.\n"
)

PLURAL_HEADING = (
    "## Architectural reviews\n\n- Reach: one module.\n- Design: one door.\n- Walk-past: one revert.\n"
)

DETAILED_AND_UPPERCASE = (
    "## ARCHITECTURE REVIEW — frontier key\n"
    "\n"
    "### REACH (the surface)\n"
    "Only the frontier key derivation.\n"
    "\n"
    "#### Design\n"
    "Reuse NormalizedUrl as the single admission door.\n"
    "\n"
    "### Walkpast\n"
    "Revert the key derivation and watch the duplicate test red.\n"
    ""
)


def _fenced(*lines: str) -> str:
    """A fenced block holding ``lines``, as a ticket pastes a template example."""
    return "```\n" + "\n".join(lines) + "\n```\n"


FENCED_TEMPLATE = "## Architecture review\n\nUse this template:\n\n" + _fenced(
    "### Reach", "### Design", "### Walk-past"
)
FENCED_REVIEW = _fenced("## Architecture review", "### Reach", "### Design", "### Walk-past")


def record(body: str, *comments: str) -> str:
    """One ``gh issue view --json body,comments`` answer: the body plus each comment."""
    return json.dumps({"body": body, "comments": [{"body": text} for text in comments]})


# The shim answers ONLY the exact ``issue view <n> --json body,comments`` argv. A token-set
# shim would answer ``issue view <n> body,comments`` (``--json`` dropped) and greenwash it.
GH_SHIM = """#!/bin/sh
if [ "$#" -ne 5 ] || [ "$1" != "issue" ] || [ "$2" != "view" ] || [ "$3" != "$ARCH_ISSUE" ] ||
   [ "$4" != "--json" ] || [ "$5" != "$ARCH_PROJECTION" ]; then
  printf 'shim: argv is not issue view <n> --json <projection>\\n' >&2
  exit 1
fi
printf '%s' "$ARCH_PAYLOAD"
"""


def run(
    tmp_path: Path,
    payload: str | None = None,
    *,
    projection: str = PROJECTION,
    direct: bool = False,
    script: Path = SCRIPT,
) -> subprocess.CompletedProcess[str]:
    """Run the check against a gh shim serving ``payload`` for the exact argv only."""
    bindir = tmp_path / "bin"
    bindir.mkdir(parents=True)
    for name in ("dirname",):
        (bindir / name).symlink_to(require_executable(name))
    gh = bindir / "gh"
    gh.write_text("#!/bin/sh\nexit 1\n" if payload is None else GH_SHIM, encoding="utf-8")
    gh.chmod(0o755)
    environment = gate_env(
        PATH=f"{bindir}{os.pathsep}{os.environ['PATH']}",
        ARCH_ISSUE=ISSUE,
        ARCH_PROJECTION=projection,
        ARCH_PAYLOAD=payload or "",
        PYTHON=sys.executable,
    )
    if direct:
        return run_cmd([str(script), ISSUE], cwd=tmp_path, env=environment)
    return run_cmd([require_executable(BASH), str(script), ISSUE], cwd=tmp_path, env=environment)


def verdict(tmp_path: Path, body: str, *comments: str) -> subprocess.CompletedProcess[str]:
    """Run the check against one issue record built from ``body`` and ``comments``."""
    return run(tmp_path, record(body, *comments))


def library_with(tmp_path: Path, mutate: Callable[[str], str]) -> Path:
    """A copy of the gate whose shell script is rewritten by ``mutate``, so a mutant can run."""
    source = read_file_text(SCRIPT)
    mutant = mutate(source)
    assert mutant != source, "the mutant did not apply"
    library = tmp_path / "scripts"
    library.mkdir()
    (library / "ticket_arch_review.sh").write_text(mutant, encoding="utf-8")
    (library / "ticket_arch_review.sh").chmod(0o755)
    (library / "ticket_arch_review.py").write_text(read_file_text(PYTHON_SCRIPT), encoding="utf-8")
    return library / "ticket_arch_review.sh"
