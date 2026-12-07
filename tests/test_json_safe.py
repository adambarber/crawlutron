"""json_safe chokepoint contract: one canonical rendering per type."""

from __future__ import annotations

import datetime
import json
import types
from dataclasses import dataclass, field

import pytest

from crawlutron.admission.credentials import origin_of
from crawlutron.models.crawl_policy import CrawlPolicy
from crawlutron.models.credential import Credential
from crawlutron.safety.json_safe import (
    MAX_JSON_INPUT_BYTES,
    ParseRefused,
    json_default,
    parse_json,
)


class TestJsonDefault:
    def test_pydantic_reducers_first(self):
        class M:
            def model_dump(self):
                return {"a": 1}

        assert json.dumps(M(), default=json_default) == '{"a": 1}'

    def test_datetime_isoformat(self):
        assert (
            json.dumps(datetime.datetime(2024, 1, 2, 3, 4, 5), default=json_default)
            == '"2024-01-02T03:04:05"'
        )
        assert json.dumps(datetime.date(2024, 1, 2), default=json_default) == '"2024-01-02"'

    def test_bytes_decoded(self):
        assert json.dumps(b"ab\xff", default=json_default) == '"ab\\ufffd"'

    def test_set_becomes_list(self):
        assert json.loads(json.dumps({1}, default=json_default)) == [1]

    def test_exception_carries_class_name(self):
        assert json.dumps(ValueError("bad"), default=json_default) == '"ValueError: bad"'

    def test_an_object_with_no_door_is_named_not_dumped(self):
        """An unknown object loses its fields rather than its secrets: the type is
        reported so a missing field is diagnosable, and no attribute is echoed."""

        class P:
            def __init__(self):
                self.x = 1
                self._hidden = 2

        rendered = json.loads(json.dumps(P(), default=json_default))
        assert set(rendered) == {"unserialized_object"}
        assert rendered["unserialized_object"].endswith(".P")

    def test_a_dataclass_projection_keeps_identity_and_masks_repr_hidden_fields(self):
        """Content identities stay distinct (a stored batch digest is one), while a
        field the class already hides from ``repr`` never renders."""

        @dataclass
        class Batch:
            name: str
            token: str = field(repr=False, default="tok")

        assert json_default(Batch(name="w")) == {"name": "w", "token": "[REDACTED]"}
        assert json_default(Batch(name="w")) != json_default(Batch(name="x"))

    def test_a_slotted_object_with_a_secret_is_refused_by_type(self):
        """A ``__slots__`` object has no ``__dict__`` to drop, so the projection
        never sees it; its repr prints the field, so the type must be refused."""

        class SlottedRepr:
            __slots__ = ("api_key",)

            def __init__(self) -> None:
                self.api_key = "SUPER-SECRET-ADMIN"

            def __repr__(self) -> str:
                return f"SlottedRepr(api_key={self.api_key!r})"

        assert "SUPER-SECRET-ADMIN" in repr(SlottedRepr())
        rendered = json.dumps(SlottedRepr(), default=json_default)
        assert "SUPER-SECRET-ADMIN" not in rendered
        assert json.loads(rendered)["unserialized_object"].endswith(".SlottedRepr")

    def test_a_slotted_value_object_with_a_declared_string_renders_it(self):
        """A slotted object that declares ``__str__`` is a value, not a bag of
        fields: refusing it would break every persisted URL (``NormalizedUrl``)."""

        class SlottedValue:
            __slots__ = ("_value",)

            def __init__(self, value: str) -> None:
                self._value = value

            def __str__(self) -> str:
                return self._value

        assert json.dumps(SlottedValue("abc"), default=json_default) == '"abc"'

    def test_a_secret_shaped_dataclass_field_masks_without_repr_false(self):
        """A field named for a secret is masked even when the class forgot
        ``repr=False``: name vocabulary is the second, independent signal."""

        @dataclass
        class Snapshot:
            origin: str
            password: str

        assert json_default(Snapshot(origin="example.test", password="hunter2")) == {
            "origin": "example.test",
            "password": "[REDACTED]",
        }

    def test_an_ordinary_dataclass_field_is_not_over_masked(self):
        """The name classifier is not over-eager: a field called ``lemons`` is data."""

        @dataclass
        class Basket:
            lemons: int

        assert json_default(Basket(lemons=3)) == {"lemons": 3}

    def test_two_distinct_named_objects_of_one_type_render_alike(self):
        """The relocated collision: a no-door object reports only its type, so two
        distinct blobs are indistinguishable here. Identity loss lives here, not a dump."""

        first = types.SimpleNamespace(digest="a")
        second = types.SimpleNamespace(digest="b")

        assert json_default(first) == json_default(second)

    def test_fallback_is_str(self):
        assert json.dumps(object(), default=json_default).startswith('"')

    def test_secretstr_redacts_never_unseals(self):
        secret = Credential(kind="bearer", token="supersecret123")

        rendered = json.dumps(secret, default=json_default)

        assert "supersecret123" not in rendered
        assert "REDACTED" in rendered

    def test_stored_policy_never_carries_a_plaintext_credential(self):
        """The write edge persists policy rows; the serializer must never be a
        secret's exit, so the stored row redacts the credential value while the
        rest of the policy round-trips."""
        origin = origin_of("https://example.test")
        policy = CrawlPolicy.model_validate(
            {
                "strategies": ["BROWSER_HEADLESS"],
                "limits": {"max_depth": 2},
                "credentials": {origin: {"kind": "bearer", "token": "supersecret123"}},
            }
        )

        rendered = json.dumps(policy.model_dump(), default=json_default)

        assert "supersecret123" not in rendered
        assert json.loads(rendered)["strategies"] == ["BROWSER_HEADLESS"]
        assert json.loads(rendered)["limits"]["max_depth"] == 2
        credential = json.loads(rendered)["credentials"][origin]
        assert credential["kind"] == "bearer"
        assert "REDACTED" in credential["token"]


class TestParseJson:
    """parse_json is the admit-or-refuse door that json_default's serializer
    never had: cap bytes, bound depth, enforce the admitted shape, and refuse
    with a message that never echoes the payload.
    """

    def test_valid_object_within_depth_is_admitted(self):
        assert parse_json('{"a": 1, "b": {"c": 2}}', expected=dict, max_depth=3) == {
            "a": 1,
            "b": {"c": 2},
        }

    def test_valid_list_within_depth_is_admitted(self):
        assert parse_json("[1, [2, 3]]", expected=list, max_depth=3) == [1, [2, 3]]

    def test_depth_over_bound_is_refused_by_name(self):
        # top object = 1, "a"'s object = 2, "b"'s object = 3; bound is 2
        with pytest.raises(ParseRefused):
            parse_json('{"a": {"b": {}}}', expected=dict, max_depth=2)

    def test_depth_at_bound_is_admitted(self):
        # top object = 1, nested object = 2; bound is 2
        assert parse_json('{"a": {}}', expected=dict, max_depth=2) == {"a": {}}

    def test_non_object_when_object_expected_is_refused_by_name(self):
        with pytest.raises(ParseRefused):
            parse_json("[1, 2, 3]", expected=dict, max_depth=5)

    def test_invalid_json_is_refused_by_name(self):
        with pytest.raises(ParseRefused):
            parse_json("{not json", expected=dict, max_depth=5)

    def test_oversized_payload_is_refused_by_name(self):
        payload = "x" * (MAX_JSON_INPUT_BYTES + 1)
        with pytest.raises(ParseRefused):
            parse_json(payload, expected=dict, max_depth=5)

    def test_refused_message_never_echoes_the_payload(self):
        secret = '{"token": "supersecret123"}'
        try:
            parse_json(secret * 100000, expected=dict, max_depth=5)
        except ParseRefused as error:
            assert "supersecret123" not in str(error)
        else:
            raise AssertionError("expected ParseRefused for an oversized payload")

    def test_parse_json_bytes_input_is_refused(self):
        with pytest.raises(ParseRefused):
            parse_json(b'{"a": 1}', expected=dict, max_depth=5)

    def test_parse_json_empty_string_is_refused(self):
        with pytest.raises(ParseRefused):
            parse_json("", expected=dict, max_depth=5)

    def test_parse_json_null_scalar_is_refused(self):
        with pytest.raises(ParseRefused):
            parse_json("null", expected=dict, max_depth=5)

    def test_parse_json_max_depth_zero_refuses_everything(self):
        with pytest.raises(ParseRefused):
            parse_json("{}", expected=dict, max_depth=0)
        with pytest.raises(ParseRefused):
            parse_json("[]", expected=list, max_depth=0)

    def test_parse_json_max_depth_one_admits_flat_refuses_nested(self):
        assert parse_json("{}", expected=dict, max_depth=1) == {}
        assert parse_json("[]", expected=list, max_depth=1) == []
        assert parse_json('{"a": 1}', expected=dict, max_depth=1) == {"a": 1}
        with pytest.raises(ParseRefused):
            parse_json('{"a": {}}', expected=dict, max_depth=1)
        with pytest.raises(ParseRefused):
            parse_json('{"a": {"b": {}}}', expected=dict, max_depth=1)
        with pytest.raises(ParseRefused):
            parse_json("[[[]]]", expected=list, max_depth=1)

    def test_parse_json_trailing_garbage_is_refused(self):
        with pytest.raises(ParseRefused):
            parse_json("{} junk", expected=dict, max_depth=5)

    def test_parse_json_unicode_escape_parses(self):
        assert parse_json(r'{"a":"\u0022"}', expected=dict, max_depth=5) == {"a": '"'}

    def test_parse_json_admits_a_tuple_of_expected_types(self):
        """The door declares ``type | tuple[type, ...]``; a tuple names every member."""
        assert parse_json('{"a": 1}', expected=(dict, list), max_depth=5) == {"a": 1}
        with pytest.raises(ParseRefused, match="dict or list"):
            parse_json('"x"', expected=(dict, list), max_depth=5)
