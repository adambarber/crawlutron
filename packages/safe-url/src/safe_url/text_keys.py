"""Typed lexical scanner for delimited key spans across whitespace gaps.

Re-exports the delimiter-aware segmenter from ``safe_url.text_key_segments``.
"""

from __future__ import annotations

from safe_url.text_key_segments import _segments as _segments

__all__ = []
