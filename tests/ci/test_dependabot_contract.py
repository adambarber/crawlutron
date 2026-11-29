"""Dependabot dependency-group contract: mutmut must not ride the bulk crawlutron-deps bump."""

from __future__ import annotations

from tests._manifest_contract import crawlutron_deps_exclude_patterns


def test_crawlutron_deps_excludes_mutmut_from_bulk_bump():
    """mutmut is excluded from the bulk group so its upgrade lands in its own PR."""
    patterns = crawlutron_deps_exclude_patterns()
    assert "mutmut" in patterns
