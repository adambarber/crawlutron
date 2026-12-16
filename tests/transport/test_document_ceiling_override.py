"""The document admission ceiling governs the wait: held words, never the process default.

A ceiling of zero or less never queues; a positive one waits at most that long and
names its own seconds in the refusal, so a dropped kwarg cannot pass these rows.
"""

from __future__ import annotations

import pytest

from crawlutron.transport.extraction_offload import EXTRACTION_ADMISSION_FLAG, extract_off_loop
from tests._extract_admission_harness import (
    SHORT_CEILING,
    extraction_is_quiescent,
    saturated_submission,
)


async def _refused_with_ceiling(monkeypatch, ceiling: float):
    assert extraction_is_quiescent(), "an earlier test spent an admission slot into this one"
    return await saturated_submission(
        monkeypatch,
        lambda: extract_off_loop(
            b"%PDF-1.4 held",
            "application/pdf",
            deadline_seconds=5.0,
            admission_ceiling_seconds=ceiling,
        ),
    )


async def test_an_explicit_ceiling_overrides_the_configured_one(monkeypatch, caplog):
    """The held ceiling governs: the refusal names it, never the process default.

    Killer mutant: drop the ``admission_ceiling_seconds`` kwarg -- the refusal then
    logs the configured 8 s wait and the pinned ``within 0.05 s`` words never appear.
    """
    assert extraction_is_quiescent(), "an earlier test spent an admission slot into this one"
    refused = await _refused_with_ceiling(monkeypatch, float(SHORT_CEILING))
    assert refused.flags == [EXTRACTION_ADMISSION_FLAG], "a saturated gate admitted the held document"
    assert f"within {SHORT_CEILING} s" in caplog.text, (
        "the refusal named the configured ceiling, not the held one"
    )


@pytest.mark.parametrize("ceiling", ["0", "-1"])
async def test_a_non_positive_ceiling_refuses_without_queueing(monkeypatch, ceiling, caplog):
    """Zero and negative never queue; a positive ceiling is the only one that waits.

    Killer mutant: resolve a non-positive ceiling to the default wait -- the refusal
    then logs the caller's 5 s budget, and the pinned ``within 0 s`` words never appear.
    """
    assert extraction_is_quiescent(), "an earlier test spent an admission slot into this one"
    refused = await _refused_with_ceiling(monkeypatch, float(ceiling))
    assert refused.flags == [EXTRACTION_ADMISSION_FLAG], f"a {ceiling} ceiling still admitted a document"
    assert "within 0 s" in caplog.text, f"the {ceiling} ceiling queued instead of refusing at once"
