"""A Direct proof must invoke the detector it claims to prove."""

from __future__ import annotations

import ast
import pathlib

import pytest

from tests._rule_test_helpers import _calls_urljoin, _urljoin_rule
from tests.rules import Direct, Rule


def _rule(probe) -> Rule:
    return _urljoin_rule(bite=lambda: Direct(probe, marker="raw urljoin", count=1))


def test_hardcoded_list_never_calling_the_detector_is_refused():
    """A hardcoded list reds, naming the rule and the missing detector call."""
    rule = _rule(probe=lambda: ["hardcoded: raw urljoin"] * 2)
    with pytest.raises(AssertionError, match="never calls the detector"):
        rule.check_bites()


def test_probe_that_calls_the_detector_passes():
    """The honest probe, unchanged, stays green."""
    tree = ast.parse("urljoin(a, b)\n")

    def probe() -> list[str]:
        return _calls_urljoin(tree, pathlib.Path("x.py"))

    _rule(probe=probe).check_bites()


def test_probe_that_calls_the_detector_but_finds_nothing_reds_on_no_offender():
    """Linkage is proven; the empty result is a separate, distinguishable failure."""
    tree = ast.parse("def f():\n    return 1\n")

    def probe() -> list[str]:
        return _calls_urljoin(tree, pathlib.Path("x.py"))

    rule = _rule(probe=probe)
    with pytest.raises(AssertionError, match="produced no offender"):
        rule.check_bites()


def test_probe_with_unbound_closure_cell_is_refused_not_crashed():
    """An empty closure cell reads as "not the detector": raises AssertionError,
    never ValueError. A probe naming a function defined after it closes over an
    empty cell, which must not crash the refusal."""

    def outer():
        def probe() -> list[str]:
            return later()  # `later` unbound when probe closes over it -> empty cell

        rule = _rule(probe=probe)
        with pytest.raises(AssertionError, match="never calls the detector"):
            rule.check_bites()

        def later():
            return ["raw urljoin"]

    outer()


def test_probe_that_closes_over_the_detector_object_passes():
    """A probe closing over the detector object itself passes via cell identity,
    exercising the closure branch (no source-name fallback)."""
    detector = _calls_urljoin

    def make_probe(detector):
        def probe() -> list[str]:
            return detector(ast.parse("urljoin(a, b)\n"), pathlib.Path("x.py"))

        return probe

    _rule(probe=make_probe(detector)).check_bites()
