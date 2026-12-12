"""json_safe chokepoint contract: one canonical rendering per type."""

from __future__ import annotations

import datetime
import io
import json
import types
from collections.abc import Callable, Iterator
from dataclasses import dataclass, field
from typing import cast

import pytest

from crawlutron.admission.credentials import origin_of
from crawlutron.models.crawl_policy import CrawlPolicy
from crawlutron.models.credential import Credential
from crawlutron.safety.json_safe import (
    MAX_JSON_INPUT_BYTES,
    DepthRefused,
    EmissionRefused,
    ParseRefused,
    dump_json,
    encode_json_bounded,
    json_default,
    parse_json,
    parse_stored_json,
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

    def test_an_exception_renders_its_type_never_its_message(self):
        """The message is free-form state: a URL, a token, or a body snippet rides it.
        Only the type -- the part a reader greps for -- is the serializer's to publish.
        """
        rendered = json.loads(
            json.dumps(ValueError("fetch failed for https://user:hunter2@host/x"), default=json_default)
        )

        assert rendered == {"exception_type": "builtins.ValueError"}
        assert "hunter2" not in json.dumps(rendered)

    def test_a_plain_exception_is_named_for_the_slot_it_filled(self):
        """The slot's own name tells a reader what the value was, so a diagnostic is
        never a bare type string that reads as a valid error code."""
        assert json_default(RuntimeError("boom")) == {"exception_type": "builtins.RuntimeError"}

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


class TestDumpJson:
    """dump_json is the one outbound rendering: allow_nan is never a caller
    choice, so a non-finite float is a refusal, never the ``Infinity``/``NaN``
    tokens that strict JSON consumers reject.
    """

    @pytest.mark.parametrize(
        "value",
        [
            {"q": float("inf")},
            {"q": float("-inf")},
            {"q": float("nan")},
            {"q": 1e999},
            {"nested": [{"deep": float("nan")}]},
        ],
    )
    def test_non_finite_is_refused_by_name(self, value):
        raw = json.dumps(value)  # the stdlib default really emits the invalid tokens
        assert "Infinity" in raw or "NaN" in raw
        with pytest.raises(EmissionRefused):
            dump_json(value)

    def test_the_refusal_is_a_value_error_for_existing_callers(self):
        assert issubclass(EmissionRefused, ValueError)

    def test_the_refusal_message_never_echoes_the_payload(self):
        payload = {"token": "supersecret123", "q": float("nan")}
        with pytest.raises(EmissionRefused) as raised:
            dump_json(payload)
        assert "supersecret123" not in str(raised.value)

    @pytest.mark.parametrize(
        "value, expected",
        [
            ({}, "{}"),
            ([], "[]"),
            (None, "null"),
            ({"q": 0.5}, '{"q": 0.5}'),
            ({"q": -0.0}, '{"q": -0.0}'),
            ({"q": 1e308}, '{"q": 1e+308}'),
            ({"q": 10**400}, json.dumps({"q": 10**400})),
        ],
    )
    def test_finite_values_render_exactly_as_stdlib(self, value, expected):
        rendered = dump_json(value)
        assert rendered == expected
        assert rendered == json.dumps(value)

    def test_allow_nan_is_not_a_caller_option(self):
        # The cast is the point: the signature must refuse the knob at CALL time too.
        unchecked = cast("Callable[..., str]", dump_json)
        for escape in (True, False):
            with pytest.raises(TypeError):
                unchecked({}, allow_nan=escape)

    def test_default_is_not_a_caller_option(self):
        unchecked = cast("Callable[..., str]", dump_json)
        with pytest.raises(TypeError):
            unchecked({}, default=str)

    def test_a_cycle_is_refused_by_name(self):
        loop: list[object] = []
        loop.append(loop)
        with pytest.raises(EmissionRefused):
            dump_json(loop)

    def test_rendering_options_pass_through(self):
        assert dump_json({"b": 1, "a": 2}, sort_keys=True, separators=(",", ":")) == '{"a":2,"b":1}'
        assert dump_json([1, 2], indent=2) == "[\n  1,\n  2\n]"

    def test_the_redaction_fallback_is_installed(self):
        assert dump_json({"t": b"ab"}) == '{"t": "ab"}'

    def test_a_non_finite_hidden_in_a_fallback_rendered_object_is_refused(self):
        """The refusal is the encoder's, so it covers values the fallback
        produces too -- not only what the caller passed natively."""

        @dataclass
        class Reading:
            value: float

        with pytest.raises(EmissionRefused):
            dump_json({"reading": Reading(value=float("nan"))})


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


def _recording_bytes_io(writes: list[int]) -> type[io.BytesIO]:
    """A BytesIO that records every write's size, so the encoder's output is counted."""

    class Recording(io.BytesIO):
        def write(self, b, /) -> int:
            writes.append(len(b))
            return super().write(b)

    return Recording


class TestEncodeJsonBounded:
    """The bounded sibling: chunks encode as they are produced, so an oversized
    payload never materialises past the cap and a refusal is never a truncation.
    """

    def test_a_payload_under_the_cap_encodes_exactly_as_the_door_renders(self):
        value = {"b": 1, "a": [1, 2], "c": "x"}
        assert encode_json_bounded(value, max_bytes=len(dump_json(value))) == dump_json(value).encode()

    def test_the_cap_is_inclusive_on_bytes(self):
        value = {"a": 1}
        size = len(dump_json(value))
        assert encode_json_bounded(value, max_bytes=size) is not None
        assert encode_json_bounded(value, max_bytes=size - 1) is None

    def test_the_cap_counts_utf8_bytes_not_characters(self):
        value = {"k": "é" * 10}
        rendered = dump_json(value, ensure_ascii=False).encode("utf-8")
        assert len(rendered) > len(dump_json(value, ensure_ascii=False))
        assert encode_json_bounded(value, max_bytes=len(rendered), ensure_ascii=False) == rendered
        assert encode_json_bounded(value, max_bytes=len(rendered) - 1, ensure_ascii=False) is None

    @pytest.mark.parametrize("value", [{"q": float("nan")}, {"q": float("inf")}], ids=["nan", "inf"])
    def test_a_non_finite_value_is_refused_not_truncated(self, value):
        with pytest.raises(EmissionRefused):
            encode_json_bounded(value, max_bytes=1024)

    def test_a_cycle_is_refused_not_truncated(self):
        loop: list[object] = []
        loop.append(loop)
        with pytest.raises(EmissionRefused):
            encode_json_bounded(loop, max_bytes=1024)

    def test_an_oversized_payload_stops_within_one_chunk_of_the_cap(self, monkeypatch):
        """Kills the mutant that renders the whole payload before comparing it to the cap."""
        value = {"results": ["x" * 200] * 5000}
        cap = 10_000
        assert len(dump_json(value)) > 4 * cap
        writes: list[int] = []
        monkeypatch.setattr(io, "BytesIO", _recording_bytes_io(writes))
        assert encode_json_bounded(value, max_bytes=cap) is None
        written, largest = sum(writes), max(writes)
        assert written > cap, f"stopped at {written} under a {cap} cap: a truncation, not a refusal"
        assert written <= cap + largest, f"wrote {written} for a {cap} cap in chunks of {largest}"
        assert largest < cap, f"one write carried {largest} bytes: the payload materialised whole"

    @pytest.mark.parametrize(
        ("value", "cap", "admitted"),
        [
            ({"a": 1}, len(dump_json({"a": 1})), True),
            ({"a": 1}, len(dump_json({"a": 1})) - 1, False),
            ({}, 2, True),
            ({}, 1, False),
        ],
        ids=["exactly-at-cap", "one-past-cap", "empty-at-cap", "empty-past-cap"],
    )
    def test_the_boundary_band_holds_on_both_sides(self, monkeypatch, value, cap, admitted):
        """The cap is a byte count of the writes: inclusive at cap, refused one past it."""
        writes: list[int] = []
        monkeypatch.setattr(io, "BytesIO", _recording_bytes_io(writes))
        encoded = encode_json_bounded(value, max_bytes=cap)
        written = sum(writes)
        if admitted:
            assert encoded == dump_json(value).encode()
            assert written == cap
        else:
            assert encoded is None
            assert written > cap


class TestStoredJsonDoor:
    """A stored column is TEXT nothing bounded at write, so depth is a read refusal."""

    def test_a_document_the_parser_cannot_decode_is_refused_not_raised(self):
        """100000 nested arrays are refused by the declared depth bound."""
        with pytest.raises(DepthRefused):
            parse_stored_json("[" * 100_000 + "]" * 100_000)

    def test_the_parser_stack_refusal_is_still_a_depth_refusal(self):
        """The backstop: a text hiding its containers from the Python walk still recurses."""

        class _HidingText(str):
            def __iter__(self) -> Iterator[str]:
                return iter("")

        with pytest.raises(DepthRefused, match="parser's stack"):
            parse_stored_json(_HidingText("[" * 100_000 + "]" * 100_000))

    def test_the_depth_refusal_is_a_parse_refusal(self):
        """The storage door catches ParseRefused: a sibling class would escape."""
        with pytest.raises(ParseRefused):
            parse_stored_json("[" * 100_000 + "]" * 100_000)

    def test_the_numeric_hook_survives_the_depth_bound(self):
        with pytest.raises(ParseRefused):
            parse_stored_json('{"n": Infinity}')

    def test_an_ordinary_document_round_trips(self):
        assert parse_stored_json('{"a": [1, {"b": null}]}') == {"a": [1, {"b": None}]}

    @pytest.mark.parametrize("raw", [b'{"a": 1}', b"\xff"], ids=["json-bytes", "blob"])
    def test_a_non_str_column_value_is_refused_not_a_type_error(self, raw):
        """SQLite hands a BLOB column back as bytes, and the depth walk iterates ints:
        the door must refuse the type by name, never raise TypeError out of the walk."""
        with pytest.raises(ParseRefused):
            parse_stored_json(raw)
