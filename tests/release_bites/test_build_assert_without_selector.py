"""Bite: build_assert.py refuses a build with no SELECTOR selected.

It proves the refusal message only; the Dockerfile COPY contract is
tests/test_dockerfile_contract.py.
"""

from __future__ import annotations

from tests.release_bites.conftest import assert_refusal, run_release_cli


def test_an_unselected_build_assert_refusal_is_named():
    """build_assert.py names the missing SELECTOR instead of failing obscurely."""
    result = run_release_cli("scripts.release.build_assert", drop=("SELECTOR",))
    assert_refusal(result, "ERROR: SELECTOR environment variable is required")
