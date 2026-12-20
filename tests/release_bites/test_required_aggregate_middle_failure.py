"""Bite: required-aggregate middle-failure.

Invokes scripts/release/install_graph.py with NAME set but VERSION missing
and asserts the specific refusal message.
"""

from __future__ import annotations

from tests.release_bites.conftest import assert_refusal, run_release_cli


def test_required_aggregate_middle_failure_refusal_message():
    """install_graph.py refuses when VERSION is missing."""
    result = run_release_cli("scripts.release.install_graph", env={"NAME": "crawlutron"}, drop=("VERSION",))
    assert_refusal(result, "ERROR: VERSION environment variable is required")
