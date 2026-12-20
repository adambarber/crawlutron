"""Bite: production-mode attach without token.

Invokes scripts/release/release_artifacts.py without GH_TOKEN and asserts
the specific credential-refusal message.
"""

from __future__ import annotations

from tests.release_bites.conftest import assert_refusal, run_release_cli


def test_production_attach_without_token_refusal_message():
    """release_artifacts.py refuses when GH_TOKEN is missing."""
    result = run_release_cli(
        "scripts.release.release_artifacts", env={"TAG": "test-v1.0.0"}, drop=("GH_TOKEN",)
    )
    assert_refusal(result, "ERROR: GH_TOKEN environment variable is required")
