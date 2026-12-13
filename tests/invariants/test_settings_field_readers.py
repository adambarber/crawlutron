"""Every declared CrawlerSettings field is read by a production consumer.

A field with no reader is accepted, documented, then silently dropped, so the read
set is measured on the settings INSTANCE over the ``_drive_app`` workload, never grepped.
"""

from __future__ import annotations

import ast
import functools
import re
import sys
import types
from collections.abc import Iterable
from dataclasses import fields
from pathlib import Path

from crawlutron.config.settings import CrawlerSettings
from tests._settings_readers_doors import armed_env, drive_app
from tests._walk_primitives import read_file_text

#: Frames that touch a field only as a side effect of copying or printing the value;
#: the NAME alone is not enough, since a function called ``replace`` is a real reader.
_SIDE_EFFECT_FRAMES = frozenset(
    {
        "__repr__",
        "__eq__",
        "__ne__",
        "__hash__",
        "__reduce__",
        "__reduce_ex__",
        "__copy__",
        "__deepcopy__",
        "replace",
        "asdict",
        "astuple",
        "_asdict_inner",
    }
)
#: The library frames those names mean a copy in; dataclass dunders are exec-compiled, so
#: a generated ``__repr__`` reports no file of its own and uses the compiler's ``<string>``.
_SIDE_EFFECT_FILES = ("dataclasses.py", "copy.py", "<string>")


class _RecordingSettings(CrawlerSettings):
    """A settings value recording each declared field, the reading file and frame."""

    def __init__(self, source: CrawlerSettings, touched: set[tuple[str, str, str]]) -> None:
        for item in fields(CrawlerSettings):
            object.__setattr__(self, item.name, getattr(source, item.name))
        object.__setattr__(self, "_touched", touched)

    def __getattribute__(self, name: str):
        frame = sys._getframe(1)
        code = frame.f_code
        if not name.startswith("_") and not _is_side_effect(code):
            object.__getattribute__(self, "_touched").add((name, code.co_filename, code.co_name))
        return object.__getattribute__(self, name)


def _is_side_effect(code: types.CodeType) -> bool:
    """Whether a frame merely copies or prints the value it reads fields off.

    Keyed on (name, file) together: a tree-wide name match would mute the gate
    for every function that happens to share a standard-library dunder's name.
    """
    return code.co_name in _SIDE_EFFECT_FRAMES and code.co_filename.endswith(_SIDE_EFFECT_FILES)


def _production_reads(touched: set[tuple[str, str, str]]) -> dict[str, set[str]]:
    """Field name -> the production files that read it, excluding test frames.

    A test that calls a production function is a real read; a test that touches the
    attribute itself is not, and a file that renders every field is a walker.
    """
    return {
        name: sources
        for name, sources in (
            (
                touched_name,
                {
                    where
                    for where_name, where, frame in touched
                    if where_name == touched_name
                    and not _in_tests(where)
                    and frame not in _field_walker_frames(Path(where).resolve().as_posix())
                },
            )
            for touched_name in {touched_name for touched_name, _, _ in touched}
        )
        if sources
    }


@functools.cache
def _field_walker_frames(path: str) -> frozenset[str]:
    """Functions in one file whose body walks ``fields()``: they render, not read.

    Credited for EVERY field the moment a settings instance reaches it
    (``models/serialization.py::_render_dataclass``) -- derived, never a roster.
    """
    source = read_file_text(Path(path))
    return frozenset(
        node.name
        for node in ast.walk(ast.parse(source))
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)) and _calls_fields(node)
    )


def _calls_fields(node: ast.FunctionDef | ast.AsyncFunctionDef) -> bool:
    """Whether the function body calls ``fields(...)`` or ``dataclasses.fields(...)``."""
    return any(
        isinstance(call, ast.Call)
        and (
            (isinstance(call.func, ast.Name) and call.func.id == "fields")
            or (
                isinstance(call.func, ast.Attribute)
                and call.func.attr == "fields"
                and isinstance(call.func.value, ast.Name)
                and call.func.value.id in ("dataclasses", "dc")
            )
        )
        for call in ast.walk(node)
    )


def _in_tests(where: str) -> bool:
    """Whether a reading frame lives under the test tree rather than in production."""
    return "/tests/" in Path(where).as_posix()


#: The render path's document extraction is a second consumer of these two; it
#: must take them from the render's held settings, never the settings home.
_RENDER_DOCUMENT_KNOBS = ("extraction_doc_timeout", "extraction_doc_acquire_timeout")


async def test_every_declared_setting_is_read_by_a_production_consumer(
    monkeypatch, tmp_path, base_url
) -> None:
    touched: set[tuple[str, str, str]] = set()
    env = armed_env(tmp_path, base_url)
    recorder = _RecordingSettings(CrawlerSettings.from_mapping(env), touched)
    await drive_app(recorder, env, monkeypatch, base_url)
    reads = _production_reads(touched)
    declared = {item.name for item in fields(CrawlerSettings)}
    assert declared, "the dataclass declares no fields: the scan read an empty roster"
    assert reads, "the workload never read a settings field: the recorder is not installed"
    unread = declared - set(reads)
    assert not unread, "declared settings no production reader touched:\n  " + "\n  ".join(
        _unread_verdicts(unread)
    )
    unattributed = [
        name
        for name in _RENDER_DOCUMENT_KNOBS
        if not any(source.endswith("transport/document.py") for source in reads.get(name, ()))
    ]
    assert not unattributed, (
        "the render document door took these knobs from somewhere else than the held settings:\n  "
        + "\n  ".join(
            f"{name}: read from {sorted(reads.get(name, ()))} -- transport/document.py never read it"
            for name in unattributed
        )
    )


def test_the_document_budget_prefers_the_explicit_budget_and_the_held_ceiling() -> None:
    """An explicit request budget is the deadline; the held ceiling always binds."""
    from crawlutron.transport.document import document_budget

    held = CrawlerSettings.from_mapping(
        {"CRAWLUTRON_EXTRACTION_DOC_TIMEOUT": "10.0", "CRAWLUTRON_EXTRACTION_DOC_ACQUIRE_TIMEOUT": "8.0"}
    )
    assert document_budget(None, held) == (10.0, 8.0)
    assert document_budget(0.5, held) == (0.5, 8.0)
    assert document_budget(None, None) == (None, None)
    assert document_budget(0.5, None) == (0.5, None)


async def test_the_renderer_forwards_its_held_settings_to_the_document_door(monkeypatch) -> None:
    """A render's held settings reach its document extraction; none means the home."""
    from crawlutron.transport import browser
    from tests._policy_factories import canonical

    seen: list[CrawlerSettings | None] = []

    async def _spy(_url, _timeout=None, *, settings=None) -> str:
        seen.append(settings)
        return "text"

    monkeypatch.setattr(browser, "extract_document_text", _spy)
    held = CrawlerSettings.from_mapping({"CRAWLUTRON_EXTRACTION_DOC_ACQUIRE_TIMEOUT": "1.5"})
    renderer = browser.BrowserRenderer(settings=held)
    try:
        assert await renderer.pdf_text_extractor(canonical("http://x/d.pdf"), 1.0) == "text"
        assert seen == [held], f"the renderer held settings but the door received {seen[-1]!r}"
        holding = browser.BrowserRenderer()
        try:
            await holding.pdf_text_extractor(canonical("http://x/d.pdf"), None)
        finally:
            await holding.close()
    finally:
        await renderer.close()
    assert seen == [held, None], "a renderer with no settings must defer to the settings home"


def _production_mentions() -> dict[str, list[tuple[str, int, str]]]:
    """Every ``.<field>`` / ``getattr`` site outside settings.py, for failure messages.

    A census cannot tell a settings read from a same-named attribute on another
    object, which is why the gate itself is the runtime recorder.
    """
    from tests._walk_trees import app_trees
    from tests.chokepoint_paths import REPO_ROOT

    declared = {item.name for item in fields(CrawlerSettings)}
    settings_module = REPO_ROOT / "packages/core/src/crawlutron/config/settings.py"
    mentions: dict[str, list[tuple[str, int, str]]] = {}
    for path, tree in app_trees():
        if path == settings_module:
            continue
        relative = path.relative_to(REPO_ROOT).as_posix()
        for node in ast.walk(tree):
            if isinstance(node, ast.Attribute) and node.attr in declared:
                mentions.setdefault(node.attr, []).append((relative, node.lineno, ast.unparse(node.value)))
            elif (
                isinstance(node, ast.Call)
                and getattr(node.func, "id", "") == "getattr"
                and len(node.args) >= 2
                and isinstance(node.args[1], ast.Constant)
                and node.args[1].value in declared
            ):
                mentions.setdefault(node.args[1].value, []).append(
                    (relative, node.lineno, ast.unparse(node.args[0]))
                )
    return mentions


#: A receiver spelling that could plausibly hold the settings value: the census
#: cannot type the receiver, so this only labels the failure message.
_SETTINGS_SHAPED = re.compile(r"settings|cls", re.IGNORECASE)


def _unread_verdicts(unread: Iterable[str]) -> list[str]:
    """Name each unread field with the situation its production mentions imply."""
    mentions = _production_mentions()
    verdicts: list[str] = []
    for name in sorted(unread):
        sites = mentions.get(name, [])
        where = ", ".join(f"{path}:{line} ({receiver})" for path, line, receiver in sites[:5])
        if not sites:
            verdicts.append(
                f"{name}: declared and named by no production source -- a new field must ship its consumer"
            )
        elif any(_SETTINGS_SHAPED.search(receiver) for _, _, receiver in sites):
            verdicts.append(f"{name}: a settings-shaped reader exists but never ran (reader drift?): {where}")
        else:
            verdicts.append(f"{name}: only same-named attributes on other objects (name collision?): {where}")
    return verdicts


def test_a_touch_from_a_test_frame_is_not_a_production_read() -> None:
    """A field touched by a test helper itself must not green the gate."""
    touched: set[tuple[str, str, str]] = set()
    recorder = _RecordingSettings(CrawlerSettings.from_mapping({}), touched)
    assert recorder.cache_dir
    assert touched, "the recorder did not record the touch"
    assert _production_reads(touched) == {}, f"a test frame was credited as production: {touched}"


def test_a_copied_or_printed_value_is_not_a_read() -> None:
    """repr/eq/asdict touch every field; counting them would green the whole gate."""
    import dataclasses

    touched: set[tuple[str, str, str]] = set()
    recorder = _RecordingSettings(CrawlerSettings.from_mapping({}), touched)
    twin = _RecordingSettings(CrawlerSettings.from_mapping({}), set())
    repr(recorder)
    assert recorder == twin
    dataclasses.asdict(recorder)
    assert not touched, f"copy shapes counted as reads: {sorted(touched)}"
    assert recorder.cache_dir  # the same instance still records a real read
    assert [name for name, _where, _frame in touched] == ["cache_dir"]


def test_the_copy_exemption_is_keyed_on_the_file_not_only_the_frame_name() -> None:
    """A ``replace`` frame in dataclasses.py is a copy; a same-named frame here is a reader.

    Killer mutant: key ``_is_side_effect`` on ``co_name`` alone -- then this test's own
    ``replace`` reads nothing and the assertion below reds.
    """
    import dataclasses

    touched: set[tuple[str, str, str]] = set()
    recorder = _RecordingSettings(CrawlerSettings.from_mapping({}), touched)

    def replace(source: CrawlerSettings) -> str:
        return source.cache_dir

    assert replace(recorder)
    assert {frame for _name, _where, frame in touched} == {"replace"}, (
        f"a same-named frame outside the stdlib copy modules was exempted: {sorted(touched)}"
    )
    assert dataclasses.asdict(recorder), "asdict renders every field"
    assert {frame for _name, _where, frame in touched} == {"replace"}, (
        "the stdlib copy frame was recorded as a reader"
    )


def test_a_field_rendering_frame_is_not_credited_as_a_reader() -> None:
    """A serialiser walking ``fields()`` sees EVERY field, so it must never credit one.

    Killer mutant: drop ``_field_walker_frames`` from the exclusion -- the walker is
    credited for ``cache_dir`` and the empty-map assertion below reds.
    """
    from tests.chokepoint_paths import REPO_ROOT

    renderer = (REPO_ROOT / "packages/core/src/crawlutron/models/serialization.py").as_posix()
    walkers = _field_walker_frames(renderer)
    assert {"_render_dataclass", "_rebuild_dataclass"} <= walkers, (
        f"the walker derivation found nothing to exclude in the serialiser: {sorted(walkers)}"
    )
    touched = {("cache_dir", renderer, "_render_dataclass")}
    assert _production_reads(touched) == {}, (
        f"a fields()-walking frame was credited as a reader: {_production_reads(touched)}"
    )
    assert _production_reads({("cache_dir", renderer, "to_dict")}) == {"cache_dir": {renderer}}, (
        "a non-walking frame in the same file must stay a reader"
    )
