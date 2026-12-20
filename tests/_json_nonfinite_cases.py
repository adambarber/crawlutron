"""Shared parametrization for the two JSON doors' non-finite refusal suites."""

from __future__ import annotations

import pytest

NONFINITE_TOKENS = ("Infinity", "-Infinity", "NaN")

nonfinite_tokens = pytest.mark.parametrize("token", NONFINITE_TOKENS)

__all__ = ["NONFINITE_TOKENS", "nonfinite_tokens"]
