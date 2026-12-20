"""Bite: install-graph retry probe.

Invokes scripts/release/install_graph.py without NAME and asserts the
specific refusal message.
"""

from __future__ import annotations

from tests.release_bites.conftest import assert_refusal, run_release_cli


def test_install_graph_retry_probe_refusal_message():
    """install_graph.py refuses when NAME is missing."""
    result = run_release_cli("scripts.release.install_graph", drop=("NAME", "VERSION"))
    assert_refusal(result, "ERROR: NAME environment variable is required")
