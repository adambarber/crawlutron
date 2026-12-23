"""Container and annotation resolution for the shared field-hint owner (#2305).

Every accepted set is derived from the live model: Optional[dict], Mapping, list,
tuple and Annotated containers all walk through the single typed annotation table.
"""

from __future__ import annotations

from collections.abc import Mapping
from typing import Annotated

import pytest
from pydantic import BaseModel, ConfigDict, Field

from crawlutron.models.crawl_request import CrawlRequest
from crawlutron.models.render_request import RenderRequest
from crawlutron.service.field_hints import error_hint_for


class _HintItem(BaseModel):
    model_config = ConfigDict(extra="forbid")
    name: str


class _HintContainerModel(BaseModel):
    model_config = ConfigDict(extra="forbid")
    optional_dict: dict[str, _HintItem] | None = None
    mapping: Mapping[str, _HintItem]
    items: list[_HintItem]
    pair: tuple[_HintItem, ...]
    annotated_dict: Annotated[dict[str, _HintItem], Field()]
    annotated_list: Annotated[list[_HintItem], Field()]


class TestFieldHintContainers:
    """The single annotation table must resolve every container/annotation form."""

    @pytest.mark.parametrize(
        ("loc", "hint"),
        [
            (["body", "optional_dict", "https://example.com/", "namex"], "name"),
            (["body", "mapping", "https://example.com/", "namex"], "name"),
            (["body", "items", "0", "namex"], "name"),
            (["body", "pair", "0", "namex"], "name"),
            (["body", "annotated_dict", "k", "namex"], "name"),
            (["body", "annotated_list", "0", "namex"], "name"),
        ],
    )
    def test_error_hint_for_container_of_model(self, loc, hint):
        entry = error_hint_for(
            {"type": "extra_forbidden", "loc": loc, "msg": "x"},
            _HintContainerModel,
        )
        assert entry.hint == hint
        assert entry.accepted == ("name",)

    def test_error_hint_for_container_without_key_omits_accepted(self):
        # A container field with no following key/index leaves the surface: accepted omitted.
        entry = error_hint_for(
            {"type": "extra_forbidden", "loc": ["body", "items", "namex"], "msg": "x"},
            _HintContainerModel,
        )
        assert entry.hint is None
        assert entry.accepted is None

    def test_error_hint_for_unknown_top_level_key_keeps_model_keys(self):
        # Unknown top-level field on a model under the bound: the reached model is the
        # request model itself, so its keys are kept (never the parent's).
        entry = error_hint_for(
            {"type": "extra_forbidden", "loc": ["body", "zzz_field"], "msg": "x"},
            RenderRequest,
        )
        assert entry.hint is None
        assert entry.accepted == tuple(sorted(RenderRequest.model_fields))

    def test_error_hint_for_over_bound_hint_without_accepted(self):
        # CrawlRequest has more than 8 fields: hint is computed from the full key set,
        # but the accepted set is omitted over the rendering bound.
        entry = error_hint_for(
            {"type": "extra_forbidden", "loc": ["body", "urll"], "msg": "x"},
            CrawlRequest,
        )
        assert entry.hint == "url"
        assert entry.accepted is None

    def test_error_hint_for_empty_loc_omits_accepted(self):
        # No loc segments: nothing to walk, accepted omitted.
        entry = error_hint_for(
            {"type": "extra_forbidden", "loc": [], "msg": "x"},
            CrawlRequest,
        )
        assert entry.hint is None
        assert entry.accepted is None

    def test_error_hint_for_non_string_offending_omits_accepted(self):
        # The offending member is not a field name: nothing to suggest.
        entry = error_hint_for(
            {"type": "extra_forbidden", "loc": ["body", 5], "msg": "x"},
            CrawlRequest,
        )
        assert entry.hint is None
        assert entry.accepted is None

    def test_error_hint_for_unknown_mid_path_omits_accepted(self):
        # An unknown member mid-path leaves the surface: accepted omitted, never the
        # parent keys.
        entry = error_hint_for(
            {"type": "extra_forbidden", "loc": ["body", "zzz_field", "x"], "msg": "x"},
            CrawlRequest,
        )
        assert entry.hint is None
        assert entry.accepted is None
