"""The arch-review check must read headed structure, never prose keywords.

Prose almost always mentions Fix and Why, so a keyword count certifies every
ticket; these tests plant both bodies and require the verdicts to differ.
"""

from __future__ import annotations

import os
import subprocess
from pathlib import Path

from scripts.executables import require_executable
from tests._gate_script_harness import gate_env
from tests._subprocess_helpers import run_cmd
from utils.paths import REPO_ROOT

SCRIPT = REPO_ROOT / "scripts" / "ticket_arch_review.sh"
ISSUE = "2009"

PROSE_ONLY = """The sitemap fan-out reads the frontier key.

Why: a duplicate URL costs an extra fetch.
Fix: derive the key from the normalized URL.
Root cause: the key ignored the fragment.
"""

HEADED = """## Architecture review

### Reach
Only the frontier key derivation.

### Design
Reuse NormalizedUrl as the single admission door.

### Walk-past
Revert the key derivation and watch the duplicate test red.
"""

PROSE_INSIDE_SECTION = """## Architecture review

Reach, design and walk-past are all described below in prose form.

The design reuses the existing key door, and the reach is one module.
"""

OUTSIDE_SECTION = """## Architecture review

### Reach
Only the frontier key derivation.

## Design
Reuse NormalizedUrl.

## Walk-past
Revert and watch it red.
"""

DETAILED_AND_UPPERCASE = """## ARCHITECTURE REVIEW — frontier key

### REACH (the surface)
Only the frontier key derivation.

#### Design
Reuse NormalizedUrl as the single admission door.

### Walkpast
Revert the key derivation and watch the duplicate test red.
"""


def _fenced(*lines: str) -> str:
    """A fenced block holding ``lines``, as a ticket pastes a template example."""
    return "```\n" + "\n".join(lines) + "\n```\n"


FENCED_TEMPLATE = "## Architecture review\n\nHere is the template every ticket should use:\n\n" + _fenced(
    "### Reach", "### Design", "### Walk-past"
)

FENCED_REVIEW = _fenced("## Architecture review", "### Reach", "### Design", "### Walk-past")


def _without_walk_past() -> str:
    """The headed review with its walk-past subsection deleted."""
    return HEADED[: HEADED.index("### Walk-past")]


def _run_with_gh_record(
    tmp_path: Path, record: str | None, expect: str = ""
) -> subprocess.CompletedProcess[str]:
    """Run the check against a gh shim answering one canned record.

    ``expect`` makes the shim require that word in argv; ``record`` None models a
    missing issue.
    """
    bindir = tmp_path / "bin"
    bindir.mkdir(parents=True)
    for name in ("bash", "awk", "dirname", "grep"):
        (bindir / name).symlink_to(require_executable(name))
    gh = bindir / "gh"
    if record is None:
        gh.write_text("#!/bin/sh\nexit 1\n")
    else:
        gh.write_text(
            """#!/bin/sh
case "$*" in *"$ARCH_EXPECT"*) ;;*)
  printf 'gh shim: argv lacks %s: %s\\n' "$ARCH_EXPECT" "$*"
  exit 1 ;;
esac
printf '%s' "$ARCH_RECORD"
"""
        )
    gh.chmod(0o755)
    return run_cmd(
        [str(SCRIPT), ISSUE],
        cwd=REPO_ROOT,
        env=gate_env(PATH=str(bindir), ARCH_RECORD=record or "", ARCH_EXPECT=expect),
    )


def test_the_script_is_executable_so_its_shebang_is_the_one_interpreter(tmp_path: Path) -> None:
    """Exec'ing the file directly is the contract; a shell prefix would pick its own."""
    assert os.access(SCRIPT, os.X_OK), f"{SCRIPT} must be executable"
    completed = _run_with_gh_record(tmp_path, HEADED)
    assert completed.returncode == 0, completed.stdout


def test_fix_and_why_prose_is_not_an_architectural_review(tmp_path: Path) -> None:
    """A body whose only structure is prose keywords must FAIL, naming what is absent."""
    completed = _run_with_gh_record(tmp_path, PROSE_ONLY)
    assert completed.returncode == 1, completed.stdout
    assert "FAIL:" in completed.stdout, completed.stdout
    assert "no '## Architecture review' heading" in completed.stdout, completed.stdout
    assert "PASS" not in completed.stdout, completed.stdout


def test_a_headed_review_with_all_three_subsections_passes(tmp_path: Path) -> None:
    """The one green shape: a review heading carrying Reach, Design and Walk-past headings."""
    completed = _run_with_gh_record(tmp_path, HEADED)
    assert completed.returncode == 0, completed.stdout
    assert "PASS: #2009 carries an architectural review" in completed.stdout, completed.stdout
    assert "FAIL" not in completed.stdout, completed.stdout


def test_a_missing_subsection_reds_and_names_it(tmp_path: Path) -> None:
    """A review with two of three subsections is red, and the message names the missing one."""
    completed = _run_with_gh_record(tmp_path, _without_walk_past())
    assert completed.returncode == 1, completed.stdout
    assert "missing required headings: Walk-past" in completed.stdout, completed.stdout
    assert "Design" not in completed.stdout, completed.stdout


def test_prose_mentions_of_the_subsections_do_not_count(tmp_path: Path) -> None:
    """Words in sentences are not headings: the review must be structure, not vocabulary."""
    completed = _run_with_gh_record(tmp_path, PROSE_INSIDE_SECTION)
    assert completed.returncode == 1, completed.stdout
    assert "missing required headings: Reach, Design, Walk-past" in completed.stdout, completed.stdout


def test_headings_outside_the_review_section_do_not_count(tmp_path: Path) -> None:
    """A top-level section after the review ends it, so its siblings are not the review's."""
    completed = _run_with_gh_record(tmp_path, OUTSIDE_SECTION)
    assert completed.returncode == 1, completed.stdout
    assert "missing required headings: Design, Walk-past" in completed.stdout, completed.stdout


def test_headings_inside_a_code_fence_are_an_example_not_a_review(tmp_path: Path) -> None:
    """A pasted template in a fence is a mention; only real headings may certify the ticket."""
    fenced_subsections = _run_with_gh_record(tmp_path / "a", FENCED_TEMPLATE)
    assert fenced_subsections.returncode == 1, fenced_subsections.stdout
    assert "missing required headings: Reach, Design, Walk-past" in fenced_subsections.stdout
    wholly_fenced = _run_with_gh_record(tmp_path / "b", FENCED_REVIEW)
    assert wholly_fenced.returncode == 1, wholly_fenced.stdout
    assert "no '## Architecture review' heading" in wholly_fenced.stdout, wholly_fenced.stdout


def test_heading_match_ignores_case_and_allows_trailing_detail(tmp_path: Path) -> None:
    """``## ARCHITECTURE REVIEW — topic`` and ``### REACH (the surface)`` are the same headings."""
    completed = _run_with_gh_record(tmp_path, DETAILED_AND_UPPERCASE)
    assert completed.returncode == 0, completed.stdout
    assert "PASS: #2009" in completed.stdout, completed.stdout


def test_a_missing_issue_reds_as_not_found(tmp_path: Path) -> None:
    """A gh read that fails is a failure, never a silent pass."""
    completed = _run_with_gh_record(tmp_path, None)
    assert completed.returncode == 1, completed.stdout
    assert "not found" in completed.stdout, completed.stdout
    assert "PASS" not in completed.stdout, completed.stdout


def test_the_check_reads_comments_where_reviews_are_recorded(tmp_path: Path) -> None:
    """Reviews land as comments, so the projection must still include them."""
    completed = _run_with_gh_record(tmp_path, HEADED, expect="--json body,comments")
    assert completed.returncode == 0, completed.stdout
    assert "PASS: #2009" in completed.stdout, completed.stdout
