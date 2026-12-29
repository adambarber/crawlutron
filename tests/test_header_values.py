"""Linear-scan contract for header value/name validation (#2408)."""

from __future__ import annotations

import pytest

import safe_url.safe_regex as safe_regex
from crawlutron.safety.header_values import (
    reject_injectable_header_name,
    reject_injectable_header_value,
    reject_injectable_header_values,
)


def _bomb(*args: object, **kwargs: object) -> object:
    raise AssertionError("bounded regex scan must not be used")


def test_header_validation_does_not_use_bounded_regex(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(safe_regex, "match_bounded", _bomb)
    monkeypatch.setattr(safe_regex, "compile_bounded", _bomb)
    # Also catch direct module bindings if the implementation imported names.
    import crawlutron.safety.header_values as header_values

    if hasattr(header_values, "match_bounded"):
        monkeypatch.setattr(header_values, "match_bounded", _bomb)
    if hasattr(header_values, "compile_bounded"):
        monkeypatch.setattr(header_values, "compile_bounded", _bomb)

    reject_injectable_header_name("X-Test")
    reject_injectable_header_value("X-Test", "safe-value-1")
    reject_injectable_header_values({"Accept": "text/plain", "X-Token": "abc123"})


@pytest.mark.parametrize(
    "name",
    [
        "X-Test",
        "Accept",
        "Content-Type",
        "If-None-Match",
        "x-ratelimit-remaining",
        "A",
        "Z9",
        "!#$%&'*+-.^_`|~0",
        "token123",
    ],
)
def test_legal_header_names_are_accepted(name: str) -> None:
    reject_injectable_header_name(name)


@pytest.mark.parametrize(
    "name",
    [
        "",
        " ",
        "X Test",
        "Bad:Name",
        "Bad(Name)",
        "Bad/Name",
        "Bad\\Name",
        "Bad@Name",
        "Bad,Name",
        "Bad;Name",
        "Bad=Name",
        "Bad<Name>",
        "Bad?Name",
        "Bad{Name}",
        "Bad[Name]",
        "Bad\"Name",
        "X-Test\n",
        "X-Test\r",
        "X-Test\t",
        "X-Tést",
        "名前",
    ],
)
def test_illegal_header_names_are_rejected(name: str) -> None:
    with pytest.raises(ValueError) as err:
        reject_injectable_header_name(name)
    assert f"header name '{name}' is not permitted" in str(err.value)


@pytest.mark.parametrize(
    "value",
    [
        "ok",
        "safe-value-1",
        "text/html,application/xhtml+xml",
        'W/"abc"',
        "a b c",
        "café",
        "日本語",
        "",
    ],
)
def test_legal_header_values_are_accepted(value: str) -> None:
    reject_injectable_header_value("X-Test", value)


@pytest.mark.parametrize(
    "value",
    [
        "a\r\nX-Injected: 1",
        "\n",
        "\r",
        "\t",
        "\x00",
        "\x1f",
        "\x7f",
        "bad\x00value",
        "bad\x0bvalue",
        "bad\x1b[31m",
        "tab\talso-bad",
    ],
)
def test_injectable_header_values_are_rejected(value: str) -> None:
    with pytest.raises(ValueError) as err:
        reject_injectable_header_value("X-Test", value)
    assert "header 'X-Test' value is not permitted" in str(err.value)


def test_map_validation_checks_name_then_value() -> None:
    with pytest.raises(ValueError) as err:
        reject_injectable_header_values({"Bad Name": "ok"})
    assert "header name 'Bad Name' is not permitted" in str(err.value)

    with pytest.raises(ValueError) as err:
        reject_injectable_header_values({"X-Test": "ok", "X-Bad": "a\nb"})
    assert "header 'X-Bad' value is not permitted" in str(err.value)


def test_map_validation_accepts_legal_map() -> None:
    reject_injectable_header_values({"Accept": "text/plain", "X-Test": "ok"})
