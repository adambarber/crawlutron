"""The arch-review check must admit every review shape the board really writes.

A gate that rejects the format tickets use certifies nothing, so the fixtures are
verbatim sections copied from live issue bodies, and failures name what is absent.
"""

from __future__ import annotations

import json
import os
import subprocess
import sys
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


def _record(body: str, *comments: str) -> str:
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


def _run(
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


def _verdict(tmp_path: Path, body: str, *comments: str) -> subprocess.CompletedProcess[str]:
    """Run the check against one issue record built from ``body`` and ``comments``."""
    return _run(tmp_path, _record(body, *comments))


def test_the_script_is_executable_so_its_shebang_is_the_one_interpreter() -> None:
    """Exec'ing the file directly is the contract; a shell prefix would pick its own."""
    assert os.access(SCRIPT, os.X_OK), f"{SCRIPT} must be executable"


def test_the_reporting_ticket_passes(tmp_path: Path) -> None:
    """#2014 is the ticket this gate exists to admit; rejecting it is the defect."""
    completed = _verdict(tmp_path, TICKET_2014_REVIEW)
    assert completed.returncode == 0, completed.stdout
    assert "PASS: #2009 carries an architectural review" in completed.stdout, completed.stdout
    assert "Reach, Design, Walk-past" in completed.stdout, completed.stdout


def test_the_board_dominant_bold_label_form_passes(tmp_path: Path) -> None:
    """#1990 is the form most live reviews use: bold label bullets under one heading."""
    completed = _verdict(tmp_path, TICKET_1990_REVIEW)
    assert completed.returncode == 0, completed.stdout
    assert "PASS: #2009" in completed.stdout, completed.stdout


def test_the_bold_label_sentence_form_passes(tmp_path: Path) -> None:
    """#1463 writes each label as a bold sentence; a sentence that OPENS with a label is one."""
    completed = _verdict(tmp_path, TICKET_1463_REVIEW)
    assert completed.returncode == 0, completed.stdout
    assert "PASS: #2009" in completed.stdout, completed.stdout


def test_the_subsection_template_form_passes(tmp_path: Path) -> None:
    """A level-3 subsection per label is that same review, written the other way."""
    completed = _verdict(tmp_path, HEADED_REVIEW)
    assert completed.returncode == 0, completed.stdout
    assert "PASS: #2009" in completed.stdout, completed.stdout


def test_a_bold_label_inside_a_deeper_heading_counts(tmp_path: Path) -> None:
    """``### **Reach:**`` is a heading whose bold text is the label, not a different shape."""
    completed = _verdict(tmp_path, BOLD_HEADING_REVIEW)
    assert completed.returncode == 0, completed.stdout
    assert "PASS: #2009" in completed.stdout, completed.stdout


def test_star_and_plus_bullets_label_as_well_as_dashes(tmp_path: Path) -> None:
    """Markdown has three bullet marks; a review written with ``*`` or ``+`` is the same review."""
    completed = _verdict(tmp_path, STAR_BULLETS)
    assert completed.returncode == 0, completed.stdout
    assert "PASS: #2009" in completed.stdout, completed.stdout


def test_an_enumeration_heading_labels_nothing(tmp_path: Path) -> None:
    """``### Reach and design are below`` names the labels; it must not deliver Reach."""
    completed = _verdict(tmp_path, ENUMERATION_HEADING)
    assert completed.returncode == 1, completed.stdout
    assert "missing required labels: Reach" in completed.stdout, completed.stdout


def test_a_walkpast_enumeration_heading_labels_nothing(tmp_path: Path) -> None:
    """``### Reach walk-past`` names two labels; the fused second token must not slip past."""
    completed = _verdict(tmp_path, WALKPAST_ENUMERATION_HEADING)
    assert completed.returncode == 1, completed.stdout
    assert "missing required labels: Reach, Walk-past" in completed.stdout, completed.stdout


def test_a_four_space_indented_bullet_is_a_code_block(tmp_path: Path) -> None:
    """Four spaces is markdown's code block, so its bullets are an example, not labels."""
    completed = _verdict(tmp_path, INDENTED_CODE_BLOCK)
    assert completed.returncode == 1, completed.stdout
    assert "missing required labels: Reach, Design, Walk-past" in completed.stdout, completed.stdout


def test_a_shallow_indent_still_labels(tmp_path: Path) -> None:
    """A list nested by up to three spaces is still a list; refusing it rejects the board."""
    completed = _verdict(tmp_path, SHALLOW_INDENT_BULLETS)
    assert completed.returncode == 0, completed.stdout
    assert "PASS: #2009" in completed.stdout, completed.stdout


def test_a_missing_label_reds_and_names_only_that_label(tmp_path: Path) -> None:
    """Two of three labels is a red that names the missing one, never the present ones."""
    without_walk_past = HEADED_REVIEW[: HEADED_REVIEW.index("### Walk-past")]
    completed = _verdict(tmp_path, without_walk_past)
    assert completed.returncode == 1, completed.stdout
    assert "missing required labels: Walk-past" in completed.stdout, completed.stdout
    assert "Design" not in completed.stdout, completed.stdout


def test_the_legacy_prose_section_reds(tmp_path: Path) -> None:
    """#1538 names its labels in a sentence; a sentence is not a label (#2014 vs #1538)."""
    completed = _verdict(tmp_path, LEGACY_1538_REVIEW)
    assert completed.returncode == 1, completed.stdout
    assert "missing required labels: Reach, Design, Walk-past" in completed.stdout, completed.stdout
    assert "PASS" not in completed.stdout, completed.stdout


def test_keyword_prose_without_a_review_heading_reds(tmp_path: Path) -> None:
    """The old gate certified this body on three keywords; failure must be visible as failure."""
    completed = _verdict(tmp_path, KEYWORD_PROSE)
    assert completed.returncode == 1, completed.stdout
    assert "no 'Architecture review' heading" in completed.stdout, completed.stdout
    assert "PASS" not in completed.stdout, completed.stdout


def test_a_label_heading_at_the_review_level_closes_the_section(tmp_path: Path) -> None:
    """A same-level ``## Design`` ends the review, so it cannot label the section it ended."""
    completed = _verdict(tmp_path, SAME_LEVEL_LABEL)
    assert completed.returncode == 1, completed.stdout
    assert "missing required labels: Design" in completed.stdout, completed.stdout


def test_labels_after_an_unclosed_fence_do_not_count(tmp_path: Path) -> None:
    """An unclosed fence runs to the end of the record, so nothing after it is structure."""
    completed = _verdict(tmp_path, UNCLOSED_FENCE_LABELS)
    assert completed.returncode == 1, completed.stdout
    assert "missing required labels: Design, Walk-past" in completed.stdout, completed.stdout


def test_a_plural_heading_is_not_the_review_wording(tmp_path: Path) -> None:
    """``Architectural reviews`` is a different phrase; the gate matches the name it asks for."""
    completed = _verdict(tmp_path, PLURAL_HEADING)
    assert completed.returncode == 1, completed.stdout
    assert "no 'Architecture review' heading" in completed.stdout, completed.stdout


def test_headings_inside_a_code_fence_are_an_example_not_a_review(tmp_path: Path) -> None:
    """A pasted template in a fence is a mention; only real headings certify a ticket."""
    fenced_labels = _verdict(tmp_path / "a", FENCED_TEMPLATE)
    assert fenced_labels.returncode == 1, fenced_labels.stdout
    assert "missing required labels: Reach, Design, Walk-past" in fenced_labels.stdout
    wholly_fenced = _verdict(tmp_path / "b", FENCED_REVIEW)
    assert wholly_fenced.returncode == 1, wholly_fenced.stdout
    assert "no 'Architecture review' heading" in wholly_fenced.stdout, wholly_fenced.stdout


def test_the_heading_and_labels_ignore_case_and_trailing_detail(tmp_path: Path) -> None:
    """``## ARCHITECTURE REVIEW — topic`` and ``### REACH (the surface)`` are the same headings."""
    completed = _verdict(tmp_path, DETAILED_AND_UPPERCASE)
    assert completed.returncode == 0, completed.stdout
    assert "PASS: #2009" in completed.stdout, completed.stdout


def test_prose_mentions_of_the_labels_do_not_count(tmp_path: Path) -> None:
    """Words in sentences are not labels: the review must be structure, not vocabulary."""
    completed = _verdict(tmp_path, PROSE_INSIDE_SECTION)
    assert completed.returncode == 1, completed.stdout
    assert "missing required labels: Reach, Design, Walk-past" in completed.stdout, completed.stdout


def test_a_missing_issue_reds_as_not_found(tmp_path: Path) -> None:
    """A gh read that fails is a failure, never a silent pass."""
    completed = _run(tmp_path, None)
    assert completed.returncode == 1, completed.stdout
    assert "not found" in completed.stdout, completed.stdout
    assert "PASS" not in completed.stdout, completed.stdout


def test_the_projection_asks_gh_for_the_body_and_comments(tmp_path: Path) -> None:
    """Reviews land as comments; the shim answers ONLY the exact ``--json body,comments`` argv."""
    completed = _run(tmp_path, _record(HEADED_REVIEW))
    assert completed.returncode == 0, completed.stdout
    assert "PASS: #2009" in completed.stdout, completed.stdout


def test_a_gh_call_without_json_is_refused(tmp_path: Path) -> None:
    """A script that drops ``--json`` gets no record, so it can never certify a review."""
    source = read_file_text(SCRIPT)
    mutant = source.replace("--json body,comments", "body,comments")
    assert mutant != source, "the --json mutant did not apply"
    library = tmp_path / "scripts"
    library.mkdir()
    (library / "ticket_arch_review.sh").write_text(mutant, encoding="utf-8")
    (library / "ticket_arch_review.sh").chmod(0o755)
    (library / "ticket_arch_review.py").write_text(read_file_text(PYTHON_SCRIPT), encoding="utf-8")
    completed = _run(tmp_path, _record(HEADED_REVIEW), script=library / "ticket_arch_review.sh")
    assert completed.returncode == 1, completed.stdout
    assert "PASS" not in completed.stdout, completed.stdout


def test_the_verdict_turns_on_the_arguments_the_script_passes(tmp_path: Path) -> None:
    """One record, three projections: only the real one is answered, so only it can pass."""
    record = _record(HEADED_REVIEW)
    real = _run(tmp_path / "real", record)
    body_only = _run(tmp_path / "body", record, projection="body")
    unknown = _run(tmp_path / "flag", record, projection="--text")
    assert real.returncode == 0, real.stdout
    for other in (body_only, unknown):
        assert other.returncode == 1, other.stdout
        assert "PASS" not in other.stdout, other.stdout
    assert body_only.stdout != real.stdout


def test_the_script_runs_from_its_own_shebang(tmp_path: Path) -> None:
    """Exec'ing the file without a shell prefix must work: the shebang picks the interpreter."""
    completed = _run(tmp_path, _record(HEADED_REVIEW), direct=True)
    assert completed.returncode == 0, completed.stdout
    assert "PASS: #2009" in completed.stdout, completed.stdout


def test_a_review_recorded_as_a_comment_is_found(tmp_path: Path) -> None:
    """A review posted as a comment sits in a different section, and must still be seen."""
    completed = _verdict(tmp_path, "The defect is described in the body.", HEADED_REVIEW)
    assert completed.returncode == 0, completed.stdout
    assert "PASS: #2009" in completed.stdout, completed.stdout
