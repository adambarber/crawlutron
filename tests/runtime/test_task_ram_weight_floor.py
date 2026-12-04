"""A zero task-RAM weight must be refused at read time, never accepted.

Zero divides the whole free budget into ``MAX_HTTP_CONCURRENCY``, so the process
would believe it bounded a lane while enforcing nothing at all (#1899).
"""

from __future__ import annotations

import importlib
import logging
from collections.abc import Generator
from contextlib import contextmanager
from types import ModuleType

import pytest

import crawlutron.runtime.pressure_sizing as sizing
from crawlutron.config.env import get_env_int

_LIMIT = 3 * 1024 * 1024 * 1024
_HTTP_DEFAULT = 48 * 1024 * 1024
_BROWSER_DEFAULT = 700 * 1024 * 1024
_DOC_DEFAULT = 300 * 1024 * 1024
_REFUSAL = "task_ram_weight_out_of_range"

_WEIGHTS = [
    ("CRAWLUTRON_HTTP_TASK_RAM_BYTES", "http_task_bytes", _HTTP_DEFAULT),
    ("CRAWLUTRON_BROWSER_TASK_RAM_BYTES", "browser_task_bytes", _BROWSER_DEFAULT),
    ("CRAWLUTRON_DOC_TASK_RAM_BYTES", "doc_task_bytes", _DOC_DEFAULT),
]


@contextmanager
def _sizing_under(monkeypatch: pytest.MonkeyPatch, **env: str) -> Generator[ModuleType, None, None]:
    """Reload the sizing module under ``env``, then reload it back to the live tree."""
    try:
        with monkeypatch.context() as patch:
            for name, value in env.items():
                patch.setenv(name, value)
            yield importlib.reload(sizing)
    finally:
        importlib.reload(sizing)


def _refusals(caplog: pytest.LogCaptureFixture, knob: str | None = None) -> list[logging.LogRecord]:
    """Every task-weight refusal record, optionally narrowed to one knob."""
    return [
        record
        for record in caplog.records
        if record.msg == _REFUSAL and (knob is None or getattr(record, "env_name", None) == knob)
    ]


@pytest.mark.parametrize(("knob", "attribute", "default"), _WEIGHTS)
def test_a_zero_weight_is_refused_by_name(monkeypatch, caplog, knob, attribute, default):
    """A zero weight is a units mistake, not "unlimited RAM": the read refuses it by name."""
    with caplog.at_level(logging.WARNING):
        with _sizing_under(monkeypatch, **{knob: "0"}) as fresh:
            budget = fresh.TaskRamBudget()
    assert getattr(budget, attribute) == default, f"{knob}=0 was accepted instead of refused"
    assert _refusals(caplog, knob), f"{knob}=0 produced no named refusal"


def test_a_one_byte_weight_is_accepted_and_sizes_the_ceiling(monkeypatch, caplog):
    """One byte is a stated intent, so it is honored: every task fits, so the cap binds."""
    with caplog.at_level(logging.WARNING):
        with _sizing_under(monkeypatch, CRAWLUTRON_HTTP_TASK_RAM_BYTES="1") as fresh:
            budget = fresh.TaskRamBudget()
            ceiling = fresh.max_http_concurrency_for(_LIMIT, 1)
    assert budget.http_task_bytes == 1
    assert ceiling == sizing.MAX_HTTP_CONCURRENCY
    assert _refusals(caplog) == []


def test_a_large_weight_is_accepted_unchanged(monkeypatch, caplog):
    """A weight far above the default is legal: nothing clamps it down to the default."""
    large = 2 * 1024 * 1024 * 1024
    with caplog.at_level(logging.WARNING):
        with _sizing_under(monkeypatch, CRAWLUTRON_HTTP_TASK_RAM_BYTES=str(large)) as fresh:
            budget = fresh.TaskRamBudget()
    assert budget.http_task_bytes == large
    assert _refusals(caplog) == []


def test_unset_weights_keep_the_documented_defaults(monkeypatch):
    """An unset knob reads the documented default, unchanged by the floor."""
    for knob, _attribute, _default in _WEIGHTS:
        monkeypatch.delenv(knob, raising=False)
    with _sizing_under(monkeypatch) as fresh:
        budget = fresh.TaskRamBudget()
    assert (budget.http_task_bytes, budget.browser_task_bytes, budget.doc_task_bytes) == (
        _HTTP_DEFAULT,
        _BROWSER_DEFAULT,
        _DOC_DEFAULT,
    )


def test_the_floor_is_what_refuses_a_zero(monkeypatch):
    """Positive control: the same env read with no floor accepts the zero, and a
    zero weight pins the ceiling to the cap -- the unbounded lane this floor ends."""
    monkeypatch.setenv("CRAWLUTRON_HTTP_TASK_RAM_BYTES", "0")
    assert get_env_int("CRAWLUTRON_HTTP_TASK_RAM_BYTES", _HTTP_DEFAULT) == 0
    assert sizing.max_http_concurrency_for(_LIMIT, 1, http_task_bytes=0) == sizing.MAX_HTTP_CONCURRENCY
