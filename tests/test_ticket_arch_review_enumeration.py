"""A heading that names the label vocabulary is prose, never a label.

The fused form (``### Walk-past ReachDesign``) once slipped through as a Walk-past label,
and a label word with prose after it must stay prose.
"""

from __future__ import annotations

from pathlib import Path

from tests._ticket_arch_review_gate import HEADED_REVIEW, verdict

#: The escape shape: the heading opens with one label and fuses the other two.
FUSED_HEADING = "## Architecture review\n\n### Walk-past ReachDesign\n- Reach: a.\n- Design: b.\n"
FUSED_REVERSED_HEADING = "## Architecture review\n\n### Walk-past DesignReach\n- Reach: a.\n- Design: b.\n"
FUSED_THREE_HEADING = (
    "## Architecture review\n\n### Walk-past ReachDesignWalkpast\n- Reach: a.\n- Design: b.\n"
)

#: Prose that opens with a label word and then names the others: still not a Design label.
LABEL_THEN_PROSE = (
    "## Architecture review\n\n**Design notes on the reach plan.**\n\n"
    "### Reach\nOne module.\n\n### Walk-past\nOne revert.\n"
)

#: ``Designed`` only STARTS with a label word, so it labels nothing either.
DESIGNED_PROSE = (
    "## Architecture review\n\n### Designed around the key door\n### Reach\nOne module.\n"
    "### Walk-past\nOne revert.\n"
)


def test_a_fused_heading_delivers_no_label(tmp_path: Path) -> None:
    """``### Walk-past ReachDesign`` names two labels in one token; it must not deliver Walk-past."""
    completed = verdict(tmp_path, FUSED_HEADING)
    assert completed.returncode == 1, completed.stdout
    assert "missing required labels: Walk-past" in completed.stdout, completed.stdout


def test_a_reversed_fused_heading_delivers_no_label(tmp_path: Path) -> None:
    """Fusion order does not matter: ``Reach``+``Design`` run together is still a mention."""
    completed = verdict(tmp_path, FUSED_REVERSED_HEADING)
    assert completed.returncode == 1, completed.stdout
    assert "missing required labels: Walk-past" in completed.stdout, completed.stdout


def test_a_three_label_fused_heading_delivers_no_label(tmp_path: Path) -> None:
    """All three labels fused into one token is the vocabulary named, not a review section."""
    completed = verdict(tmp_path, FUSED_THREE_HEADING)
    assert completed.returncode == 1, completed.stdout
    assert "missing required labels: Walk-past" in completed.stdout, completed.stdout


def test_a_label_word_followed_by_prose_delivers_no_label(tmp_path: Path) -> None:
    """``**Design notes on the reach plan.**`` is a sentence about the labels, not one."""
    completed = verdict(tmp_path, LABEL_THEN_PROSE)
    assert completed.returncode == 1, completed.stdout
    assert "missing required labels: Design" in completed.stdout, completed.stdout


def test_a_word_that_only_starts_with_a_label_delivers_no_label(tmp_path: Path) -> None:
    """``Designed`` is not ``Design``: only whole label names may open a label heading."""
    completed = verdict(tmp_path, DESIGNED_PROSE)
    assert completed.returncode == 1, completed.stdout
    assert "missing required labels: Design" in completed.stdout, completed.stdout


def test_the_real_review_still_passes_with_the_vocabulary_guard(tmp_path: Path) -> None:
    """The guard must not over-reach: a real label-per-heading review still certifies."""
    completed = verdict(tmp_path, HEADED_REVIEW)
    assert completed.returncode == 0, completed.stdout
    assert "PASS: #2009" in completed.stdout, completed.stdout
