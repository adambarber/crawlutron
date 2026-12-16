"""The LiteralChecked construction belt: forgetting super() cannot drop the check."""

from __future__ import annotations

from dataclasses import dataclass
from typing import cast

import pytest

from crawlutron.models.crawl_strategy_attempt import CrawlStrategyAttempt
from crawlutron.models.literal_checked import LiteralChecked
from crawlutron.models.taxonomy import Classification
from crawlutron.vocabulary.taxonomy import ResultStatus


@dataclass(frozen=True)
class _ForgetfulResult(LiteralChecked):
    """A subclass whose own __post_init__ does NOT call super().__post_init__()."""

    status: ResultStatus
    classification: Classification

    def __post_init__(self) -> None:
        object.__setattr__(self, "status", self.status)  # subclass work, no super()


def test_a_subclass_that_forgets_super_still_rejects_a_non_member():
    """Forgetting ``super().__post_init__()`` cannot smuggle an out-of-taxonomy
    value: the base wraps the subclass's ``__post_init__`` at class creation,
    so the taxonomy check runs after the subclass's own work either way.
    """
    # The hostile value arrives at runtime through an untyped boundary (a wire
    # body, an env var); build the out-of-taxonomy str at that boundary's type.
    hostile = "not-" + "a-status"
    with pytest.raises(ValueError, match="not a member"):
        _ForgetfulResult(status=cast(ResultStatus, hostile), classification=Classification.rendered)


def test_a_subclass_that_forgets_super_still_rejects_a_disagreeing_pair():
    with pytest.raises(ValueError, match="disagrees"):
        _ForgetfulResult(status="success", classification=Classification.network_error)


def test_valid_values_still_construct_through_the_belt():
    record = _ForgetfulResult(status="success", classification=Classification.rendered)
    assert record.status == "success"


@dataclass(frozen=True, slots=True)
class _SlottedResult(LiteralChecked):
    status: ResultStatus
    classification: Classification


def test_none_status_is_refused_when_the_annotation_is_not_optional():
    """Kills the mutant that exempts None globally instead of inspecting the annotation."""
    with pytest.raises(ValueError, match="status=None"):
        CrawlStrategyAttempt(
            strategy=None,
            status=cast(ResultStatus, None),
            classification=Classification.rendered,
            http_status=None,
            content_type=None,
            elapsed_ms=0,
        )


def test_a_slotted_subclass_still_rejects_a_non_member():
    """Kills the mutant that validates only obj.__dict__ and sees no slotted fields."""
    hostile = "not-" + "a-status"
    with pytest.raises(ValueError, match="not a member"):
        _SlottedResult(status=cast(ResultStatus, hostile), classification=Classification.rendered)


def test_a_slotted_subclass_rejects_a_disagreeing_pair():
    """Kills the mutant that reads taxonomy pairs from obj.__dict__ only."""
    with pytest.raises(ValueError, match="disagrees"):
        _SlottedResult(status="success", classification=Classification.network_error)


def test_genuinely_optional_literal_fields_accept_none():
    """The quiet direction: None is admitted where the annotation says Optional."""
    attempt = CrawlStrategyAttempt(
        strategy=None,
        status="success",
        classification=Classification.rendered,
        http_status=None,
        content_type=None,
        elapsed_ms=0,
        error=None,
    )
    assert attempt.strategy is None and attempt.error is None
