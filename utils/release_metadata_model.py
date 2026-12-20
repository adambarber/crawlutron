"""Typed release metadata shared by the root manifest and rendered members."""

from __future__ import annotations

from dataclasses import dataclass


@dataclass(frozen=True)
class RootMetadata:
    """Root classifiers and urls copied into every member manifest."""

    classifiers: tuple[str, ...]
    urls: dict[str, str]
