"""Every CrawlerSettings field is returned by a reader, derived from the readers themselves.

RECOGNIZED_SETTING_KEYS is derived from the dataclass fields, so a declared field with no
reader is accepted from the environment and then silently dropped (#1974).
"""

from __future__ import annotations

import ast
import inspect
from collections.abc import Callable, Mapping
from dataclasses import fields
from types import FunctionType
from typing import get_type_hints

import crawlutron.config.settings as settings_mod
from crawlutron.config.settings import CrawlerSettings

_Reader = Callable[[type[CrawlerSettings], Mapping[str, str]], Mapping[str, object]]


def _is_fields_shape(hint: object) -> bool:
    """True for the readers' declared TypedDict return shape, not for a plain dict."""
    return isinstance(hint, type) and issubclass(hint, dict) and hasattr(hint, "__required_keys__")


def _return_annotation(function: FunctionType) -> object:
    """Resolve a reader's return hint, with ``CrawlerSettings`` visible to TYPE_CHECKING imports."""
    globalns = {**function.__globals__, "CrawlerSettings": CrawlerSettings}
    return get_type_hints(function, globalns=globalns).get("return")


def _reader_functions() -> dict[str, _Reader]:
    """Module functions whose signature is the readers' ``(cls, source) -> TypedDict``."""
    readers: dict[str, _Reader] = {}
    for name, function in vars(settings_mod).items():
        if not inspect.isfunction(function):
            continue
        parameters = list(inspect.signature(function).parameters.values())
        if [parameter.name for parameter in parameters] != ["cls", "source"]:
            continue
        if not _is_fields_shape(_return_annotation(function)):
            continue
        # isfunction plus the signature and return-shape checks make this assignable.
        readers[name] = function
    return readers


def _wired_reader_names() -> set[str]:
    """Names of the module functions ``from_mapping`` actually calls."""
    tree = ast.parse(inspect.getsource(settings_mod))
    for node in ast.walk(tree):
        if not (isinstance(node, ast.ClassDef) and node.name == "CrawlerSettings"):
            continue
        for item in node.body:
            if isinstance(item, ast.FunctionDef) and item.name == "from_mapping":
                return {
                    call.func.id
                    for call in ast.walk(item)
                    if isinstance(call, ast.Call) and isinstance(call.func, ast.Name)
                }
    return set()


def _wired_readers() -> dict[str, _Reader]:
    """The reader-shaped functions ``from_mapping`` actually consumes."""
    wired = _wired_reader_names()
    return {name: reader for name, reader in _reader_functions().items() if name in wired}


def _parity_failures(readers: Mapping[str, _Reader]) -> list[str]:
    """Fields no reader returns, then reader keys that are not fields."""
    declared = {item.name for item in fields(CrawlerSettings)}
    returned: set[str] = set()
    for reader in readers.values():
        returned.update(reader(CrawlerSettings, {}))
    return [
        *(f"field with no reader: {name}" for name in sorted(declared - returned)),
        *(f"reader key that is not a field: {name}" for name in sorted(returned - declared)),
    ]


def test_every_settings_field_is_returned_by_a_wired_reader() -> None:
    """A field no wired reader returns is accepted from the environment, then discarded."""
    assert not (failures := _parity_failures(_wired_readers())), failures


def test_every_reader_is_wired_into_from_mapping() -> None:
    """A reader defined but never called by ``from_mapping`` reads nothing at all."""
    unwired = sorted(set(_reader_functions()) - _wired_reader_names())
    assert not unwired, f"reader functions from_mapping never calls: {unwired}"


def test_a_planted_reader_omitting_a_field_is_named() -> None:
    """The forward direction fires on a plant: a reader that skips a field is named."""
    declared = sorted(item.name for item in fields(CrawlerSettings) if item.name != "cookie_jar_path")
    planted: dict[str, _Reader] = {"_planted_fields": lambda cls, source: dict.fromkeys(declared, "")}
    assert _parity_failures(planted) == ["field with no reader: cookie_jar_path"]


def test_a_planted_reader_key_that_is_not_a_field_is_named() -> None:
    """The reverse direction fires too: a misspelled reader key is reported, not passed."""
    declared = sorted(item.name for item in fields(CrawlerSettings))
    planted: dict[str, _Reader] = {
        "_planted_fields": lambda cls, source: dict.fromkeys(declared, "") | {"phantom": ""}
    }
    assert _parity_failures(planted) == ["reader key that is not a field: phantom"]
