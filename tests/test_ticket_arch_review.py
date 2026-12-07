"""The arch-review check must admit every review shape the board really writes.

A gate that rejects the format tickets use certifies nothing, so the fixtures are
verbatim sections copied from live issue bodies, and failures name what is absent.
"""

from __future__ import annotations

import os
from pathlib import Path

from tests._ticket_arch_review_gate import (
    BOLD_HEADING_REVIEW,
    DETAILED_AND_UPPERCASE,
    ENUMERATION_HEADING,
    FENCED_REVIEW,
    FENCED_TEMPLATE,
    HEADED_REVIEW,
    INDENTED_CODE_BLOCK,
    KEYWORD_PROSE,
    LEGACY_1538_REVIEW,
    PLURAL_HEADING,
    PROSE_INSIDE_SECTION,
    SAME_LEVEL_LABEL,
    SCRIPT,
    SHALLOW_INDENT_BULLETS,
    STAR_BULLETS,
    TICKET_1463_REVIEW,
    TICKET_1990_REVIEW,
    TICKET_2014_REVIEW,
    UNCLOSED_FENCE_LABELS,
    WALKPAST_ENUMERATION_HEADING,
    library_with,
    record,
    run,
    verdict,
)


def test_the_script_is_executable_so_its_shebang_is_the_one_interpreter() -> None:
    """Exec'ing the file directly is the contract; a shell prefix would pick its own."""
    assert os.access(SCRIPT, os.X_OK), f"{SCRIPT} must be executable"


def test_the_reporting_ticket_passes(tmp_path: Path) -> None:
    """#2014 is the ticket this gate exists to admit; rejecting it is the defect."""
    completed = verdict(tmp_path, TICKET_2014_REVIEW)
    assert completed.returncode == 0, completed.stdout
    assert "PASS: #2009 carries an architectural review" in completed.stdout, completed.stdout
    assert "Reach, Design, Walk-past" in completed.stdout, completed.stdout


def test_the_board_dominant_bold_label_form_passes(tmp_path: Path) -> None:
    """#1990 is the form most live reviews use: bold label bullets under one heading."""
    completed = verdict(tmp_path, TICKET_1990_REVIEW)
    assert completed.returncode == 0, completed.stdout
    assert "PASS: #2009" in completed.stdout, completed.stdout


def test_the_bold_label_sentence_form_passes(tmp_path: Path) -> None:
    """#1463 writes each label as a bold sentence; a sentence that OPENS with a label is one."""
    completed = verdict(tmp_path, TICKET_1463_REVIEW)
    assert completed.returncode == 0, completed.stdout
    assert "PASS: #2009" in completed.stdout, completed.stdout


def test_the_subsection_template_form_passes(tmp_path: Path) -> None:
    """A level-3 subsection per label is that same review, written the other way."""
    completed = verdict(tmp_path, HEADED_REVIEW)
    assert completed.returncode == 0, completed.stdout
    assert "PASS: #2009" in completed.stdout, completed.stdout


def test_a_bold_label_inside_a_deeper_heading_counts(tmp_path: Path) -> None:
    """``### **Reach:**`` is a heading whose bold text is the label, not a different shape."""
    completed = verdict(tmp_path, BOLD_HEADING_REVIEW)
    assert completed.returncode == 0, completed.stdout
    assert "PASS: #2009" in completed.stdout, completed.stdout


def test_star_and_plus_bullets_label_as_well_as_dashes(tmp_path: Path) -> None:
    """Markdown has three bullet marks; a review written with ``*`` or ``+`` is the same review."""
    completed = verdict(tmp_path, STAR_BULLETS)
    assert completed.returncode == 0, completed.stdout
    assert "PASS: #2009" in completed.stdout, completed.stdout


def test_an_enumeration_heading_labels_nothing(tmp_path: Path) -> None:
    """``### Reach and design are below`` names the labels; it must not deliver Reach."""
    completed = verdict(tmp_path, ENUMERATION_HEADING)
    assert completed.returncode == 1, completed.stdout
    assert "missing required labels: Reach" in completed.stdout, completed.stdout


def test_a_walkpast_enumeration_heading_labels_nothing(tmp_path: Path) -> None:
    """``### Reach walk-past`` names two labels; the fused second token must not slip past."""
    completed = verdict(tmp_path, WALKPAST_ENUMERATION_HEADING)
    assert completed.returncode == 1, completed.stdout
    assert "missing required labels: Reach, Walk-past" in completed.stdout, completed.stdout


def test_a_four_space_indented_bullet_is_a_code_block(tmp_path: Path) -> None:
    """Four spaces is markdown's code block, so its bullets are an example, not labels."""
    completed = verdict(tmp_path, INDENTED_CODE_BLOCK)
    assert completed.returncode == 1, completed.stdout
    assert "missing required labels: Reach, Design, Walk-past" in completed.stdout, completed.stdout


def test_a_shallow_indent_still_labels(tmp_path: Path) -> None:
    """A list nested by up to three spaces is still a list; refusing it rejects the board."""
    completed = verdict(tmp_path, SHALLOW_INDENT_BULLETS)
    assert completed.returncode == 0, completed.stdout
    assert "PASS: #2009" in completed.stdout, completed.stdout


def test_a_missing_label_reds_and_names_only_that_label(tmp_path: Path) -> None:
    """Two of three labels is a red that names the missing one, never the present ones."""
    without_walk_past = HEADED_REVIEW[: HEADED_REVIEW.index("### Walk-past")]
    completed = verdict(tmp_path, without_walk_past)
    assert completed.returncode == 1, completed.stdout
    assert "missing required labels: Walk-past" in completed.stdout, completed.stdout
    assert "Design" not in completed.stdout, completed.stdout


def test_the_legacy_prose_section_reds(tmp_path: Path) -> None:
    """#1538 names its labels in a sentence; a sentence is not a label (#2014 vs #1538)."""
    completed = verdict(tmp_path, LEGACY_1538_REVIEW)
    assert completed.returncode == 1, completed.stdout
    assert "missing required labels: Reach, Design, Walk-past" in completed.stdout, completed.stdout
    assert "PASS" not in completed.stdout, completed.stdout


def test_keyword_prose_without_a_review_heading_reds(tmp_path: Path) -> None:
    """The old gate certified this body on three keywords; failure must be visible as failure."""
    completed = verdict(tmp_path, KEYWORD_PROSE)
    assert completed.returncode == 1, completed.stdout
    assert "no 'Architecture review' heading" in completed.stdout, completed.stdout
    assert "PASS" not in completed.stdout, completed.stdout


def test_a_label_heading_at_the_review_level_closes_the_section(tmp_path: Path) -> None:
    """A same-level ``## Design`` ends the review, so it cannot label the section it ended."""
    completed = verdict(tmp_path, SAME_LEVEL_LABEL)
    assert completed.returncode == 1, completed.stdout
    assert "missing required labels: Design" in completed.stdout, completed.stdout


def test_labels_after_an_unclosed_fence_do_not_count(tmp_path: Path) -> None:
    """An unclosed fence runs to the end of the record, so nothing after it is structure."""
    completed = verdict(tmp_path, UNCLOSED_FENCE_LABELS)
    assert completed.returncode == 1, completed.stdout
    assert "missing required labels: Design, Walk-past" in completed.stdout, completed.stdout


def test_a_plural_heading_is_not_the_review_wording(tmp_path: Path) -> None:
    """``Architectural reviews`` is a different phrase; the gate matches the name it asks for."""
    completed = verdict(tmp_path, PLURAL_HEADING)
    assert completed.returncode == 1, completed.stdout
    assert "no 'Architecture review' heading" in completed.stdout, completed.stdout


def test_headings_inside_a_code_fence_are_an_example_not_a_review(tmp_path: Path) -> None:
    """A pasted template in a fence is a mention; only real headings certify a ticket."""
    fenced_labels = verdict(tmp_path / "a", FENCED_TEMPLATE)
    assert fenced_labels.returncode == 1, fenced_labels.stdout
    assert "missing required labels: Reach, Design, Walk-past" in fenced_labels.stdout
    wholly_fenced = verdict(tmp_path / "b", FENCED_REVIEW)
    assert wholly_fenced.returncode == 1, wholly_fenced.stdout
    assert "no 'Architecture review' heading" in wholly_fenced.stdout, wholly_fenced.stdout


def test_the_heading_and_labels_ignore_case_and_trailing_detail(tmp_path: Path) -> None:
    """``## ARCHITECTURE REVIEW — topic`` and ``### REACH (the surface)`` are the same headings."""
    completed = verdict(tmp_path, DETAILED_AND_UPPERCASE)
    assert completed.returncode == 0, completed.stdout
    assert "PASS: #2009" in completed.stdout, completed.stdout


def test_prose_mentions_of_the_labels_do_not_count(tmp_path: Path) -> None:
    """Words in sentences are not labels: the review must be structure, not vocabulary."""
    completed = verdict(tmp_path, PROSE_INSIDE_SECTION)
    assert completed.returncode == 1, completed.stdout
    assert "missing required labels: Reach, Design, Walk-past" in completed.stdout, completed.stdout


def test_a_missing_issue_reds_as_not_found(tmp_path: Path) -> None:
    """A gh read that fails is a failure, never a silent pass."""
    completed = run(tmp_path, None)
    assert completed.returncode == 1, completed.stdout
    assert "not found" in completed.stdout, completed.stdout
    assert "PASS" not in completed.stdout, completed.stdout


def test_the_projection_asks_gh_for_the_body_and_comments(tmp_path: Path) -> None:
    """Reviews land as comments; the shim answers ONLY the exact ``--json body,comments`` argv."""
    completed = run(tmp_path, record(HEADED_REVIEW))
    assert completed.returncode == 0, completed.stdout
    assert "PASS: #2009" in completed.stdout, completed.stdout


def test_a_gh_call_without_json_is_refused(tmp_path: Path) -> None:
    """A script that drops ``--json`` gets no record, so it can never certify a review."""
    script = library_with(tmp_path, lambda source: source.replace("--json body,comments", "body,comments"))
    completed = run(tmp_path, record(HEADED_REVIEW), script=script)
    assert completed.returncode == 1, completed.stdout
    assert "PASS" not in completed.stdout, completed.stdout


def test_the_verdict_turns_on_the_arguments_the_script_passes(tmp_path: Path) -> None:
    """One record, three projections: only the real one is answered, so only it can pass."""
    payload = record(HEADED_REVIEW)
    real = run(tmp_path / "real", payload)
    body_only = run(tmp_path / "body", payload, projection="body")
    unknown = run(tmp_path / "flag", payload, projection="--text")
    assert real.returncode == 0, real.stdout
    for other in (body_only, unknown):
        assert other.returncode == 1, other.stdout
        assert "PASS" not in other.stdout, other.stdout
    assert body_only.stdout != real.stdout


def test_the_script_runs_from_its_own_shebang(tmp_path: Path) -> None:
    """Exec'ing the file without a shell prefix must work: the shebang picks the interpreter."""
    completed = run(tmp_path, record(HEADED_REVIEW), direct=True)
    assert completed.returncode == 0, completed.stdout
    assert "PASS: #2009" in completed.stdout, completed.stdout


def test_a_review_recorded_as_a_comment_is_found(tmp_path: Path) -> None:
    """A review posted as a comment sits in a different section, and must still be seen."""
    completed = verdict(tmp_path, "The defect is described in the body.", HEADED_REVIEW)
    assert completed.returncode == 0, completed.stdout
    assert "PASS: #2009" in completed.stdout, completed.stdout
