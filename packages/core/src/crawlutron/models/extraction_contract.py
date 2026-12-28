"""Extraction contracts: schema-first, citation-anchored, fail-loud field extraction."""

from __future__ import annotations

from typing import Annotated, Self

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

__all__ = ["ExtractionContract"]

#: Contract names must be short, caller-meaningful spellings -- no empty or
#: whitespace-only names, and a ceiling so a policy cannot flood the evaluator.
_MAX_CONTRACT_NAME = 64
#: A selector string must stay readable and bounded.
_MAX_SELECTOR_LENGTH = 256
#: Every fallback value except ``none`` is refused pre-1.0 (fail-closed identity).
_FALLBACK_NONE = "none"


class _FieldSelector(BaseModel):
    """One extraction selector for a contract field: ``css`` required, ``attribute`` optional."""

    model_config = ConfigDict(extra="forbid", protected_namespaces=())

    css: Annotated[str | None, Field(description="CSS selector matched against the page DOM.")] = None
    attribute: Annotated[
        str | None,
        Field(
            description="Optional HTML attribute name read from each CSS-matched node; "
            "only valid together with ``css``."
        ),
    ] = None
    many: Annotated[
        bool, Field(description="Collect every match into a list instead of the first match only.")
    ] = False
    required: Annotated[
        bool,
        Field(
            description="The field must be present and non-null in the extracted data, "
            "else the contract is unsatisfied."
        ),
    ] = False

    @field_validator("css")
    @classmethod
    def _validate_css_selector(
        _cls: type[ExtractionContract] | type[object], value: str | None
    ) -> str | None:
        """One owner for CSS syntax: the extract validator, never a second engine."""
        if value is None:
            return None
        from crawlutron_extract import SelectorError, validate_css

        try:
            validate_css(value)
        except SelectorError as exc:
            raise ValueError(f"css selector refused: {exc}") from exc
        if len(value) > _MAX_SELECTOR_LENGTH:
            raise ValueError(f"css selector may carry at most {_MAX_SELECTOR_LENGTH} characters")
        return value

    @field_validator("attribute")
    @classmethod
    def _validate_attribute_name(
        _cls: type[ExtractionContract] | type[object], value: str | None
    ) -> str | None:
        if value is None:
            return None
        if not value.strip():
            raise ValueError("attribute must not be empty")
        if len(value) > _MAX_SELECTOR_LENGTH:
            raise ValueError(f"attribute name may carry at most {_MAX_SELECTOR_LENGTH} characters")
        return value.strip()

    @model_validator(mode="after")
    def _require_css_selector(self) -> Self:
        """Refuse a field without ``css``; ``attribute`` is only valid with ``css``."""
        if self.css is None:
            if self.attribute is not None:
                raise ValueError(
                    "field must declare 'css'; 'attribute' is optional and only valid with 'css'"
                )
            raise ValueError("field must declare 'css'")
        return self


class ExtractionContract(BaseModel):
    """One schema-first extraction contract declared in ``policy.extraction_contracts``."""

    model_config = ConfigDict(
        extra="forbid",
        protected_namespaces=(),
        populate_by_name=True,
        validate_by_alias=True,
        serialize_by_alias=True,
    )

    name: Annotated[
        str,
        Field(
            min_length=1,
            max_length=_MAX_CONTRACT_NAME,
            description="Stable contract identity; keys the per-result contracts block.",
        ),
    ]
    schema_: Annotated[
        dict[str, object],
        Field(
            alias="schema",
            serialization_alias="schema",
            description="Bounded JSON-Schema subset (type/properties/required/enum/format/ "
            "min*/max*/pattern/$defs/$ref) the extracted data must satisfy.",
        ),
    ]
    selectors: Annotated[
        dict[str, _FieldSelector],
        Field(
            description="One selector per extracted field, keyed by field name.",
        ),
    ]
    fallback: Annotated[
        str,
        Field(
            description="Failure fallback. Pre-1.0 only ``none`` is accepted: a schema miss "
            "is the loud ``contract_unsatisfied`` classification.",
        ),
    ] = "none"

    @field_validator("name", mode="after")
    @classmethod
    def _refuse_blank_name(_cls: type[ExtractionContract], value: str) -> str:
        """An empty or whitespace-only name is indistinguishable from omission."""
        if not value.strip():
            raise ValueError("contract name must not be empty or whitespace-only")
        return value

    @field_validator("selectors")
    @classmethod
    def _refuse_empty_selectors(
        _cls: type[ExtractionContract], value: dict[str, _FieldSelector]
    ) -> dict[str, _FieldSelector]:
        """A contract without fields extracts nothing and can never be satisfied."""
        if not value:
            raise ValueError("contract must declare at least one selector field")
        return value

    @field_validator("schema_")
    @classmethod
    def _compile_bounded_schema(
        _cls: type[ExtractionContract], value: dict[str, object]
    ) -> dict[str, object]:
        """Compile-time schema validation: refuse anything the evaluator cannot honour."""
        from crawlutron.extraction.contracts import compile_schema

        compile_schema(value)
        return value

    @field_validator("fallback")
    @classmethod
    def _refuse_non_none_fallback(_cls: type[ExtractionContract], value: str) -> str:
        """Every fallback but ``none`` reintroduces silent-loss semantics we refuse pre-1.0."""
        if value != _FALLBACK_NONE:
            raise ValueError(
                "contract fallback must be 'none'; non-'none' fallbacks are refused "
                "with invalid_policy_extraction_contracts pre-1.0"
            )
        return value
