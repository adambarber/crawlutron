"""Extraction-contract safety caps."""

from __future__ import annotations

from typing import Final

from crawlutron.runtime.cap_inventory_model import SAFETY, CapRow

EXTRACTION_SAFETY_CAPS: Final[tuple[CapRow, ...]] = (
    CapRow(
        "packages/core/src/crawlutron/extraction/_contract_compile.py",
        "_MAX_CONTRACTS",
        SAFETY,
        "max contracts per policy to bound evaluation work",
    ),
    CapRow(
        "packages/core/src/crawlutron/extraction/_contract_compile.py",
        "_MAX_SCHEMA_NODES",
        SAFETY,
        "schema node budget against hostile oversized schemas",
    ),
    CapRow(
        "packages/core/src/crawlutron/extraction/_contract_compile.py",
        "_MAX_DEFS_DEPTH",
        SAFETY,
        "defs recursion depth cap against cyclic refs",
    ),
    CapRow(
        "packages/core/src/crawlutron/extraction/_contract_compile.py",
        "_MAX_ENUM",
        SAFETY,
        "enum value count cap against oversized enums",
    ),
    CapRow(
        "packages/core/src/crawlutron/extraction/_contract_compile.py",
        "_MAX_FIELDS",
        SAFETY,
        "property count cap against wide schemas",
    ),
    CapRow(
        "packages/core/src/crawlutron/extraction/_contract_compile.py",
        "_MAX_VIOLATIONS",
        SAFETY,
        "violation list cap to bound response size",
    ),
    CapRow(
        "packages/core/src/crawlutron/extraction/_contract_compile.py",
        "_MAX_MESSAGE",
        SAFETY,
        "violation message length cap for responses",
    ),
    CapRow(
        "packages/core/src/crawlutron/models/extraction_contract.py",
        "_MAX_CONTRACT_NAME",
        SAFETY,
        "contract name length cap for identity",
    ),
    CapRow(
        "packages/core/src/crawlutron/models/extraction_contract.py",
        "_MAX_SELECTOR_LENGTH",
        SAFETY,
        "selector string length cap for css",
    ),
)
