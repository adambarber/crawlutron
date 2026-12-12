"""One spill door: the None contract plus conditional body stripping live here,
and every spill writer delegates to it (#1577)."""

from __future__ import annotations

import pytest

from crawlutron.orchestration.admission_stall import spill_result
from crawlutron.storage.result_store import CrawlSpillStore, PayloadTooLargeError
from tests._policy_factories import UNRESTRICTED_HOST_POLICY
from tests._result_builders import engine_result


async def test_none_spill_drops_the_result_without_a_put():
    """A None spill is a no-op: the door drops the result and raises nothing."""
    result = engine_result("https://example.test/0", "rendered")
    await spill_result(None, "r-probe", 0, result, include_html=True)


async def test_include_html_false_strips_html_and_text(tmp_path):
    """include_html=False strips html and text before the write; the door owns it."""
    store = CrawlSpillStore(tmp_path / "s.db")
    try:
        result = engine_result("https://example.test/0", "rendered", html="<b>body</b>", text="body")
        await spill_result(store, "r-probe", 0, result, include_html=False)
        out = await store.aload_ordered("r-probe", policy=UNRESTRICTED_HOST_POLICY)
        assert out[0].html is None
        assert out[0].text is None
    finally:
        store.close()


async def test_include_text_false_strips_text_and_keeps_html(tmp_path):
    """include_text=False clears text alone: each knob owns its field.

    The html knob survives, so this is the arm where only the text knob can
    strip text -- a config combining include_html=true with include_text=false.
    """
    store = CrawlSpillStore(tmp_path / "s.db")
    try:
        result = engine_result("https://example.test/0", "rendered", html="<b>body</b>", text="body")
        await spill_result(store, "r-probe", 0, result, include_html=True, include_text=False)
        out = await store.aload_ordered("r-probe", policy=UNRESTRICTED_HOST_POLICY)
        assert out[0].html == "<b>body</b>"
        assert out[0].text is None
    finally:
        store.close()


async def test_include_text_true_keeps_text(tmp_path):
    """Quiet row: include_text=True leaves the text field alone."""
    store = CrawlSpillStore(tmp_path / "s.db")
    try:
        result = engine_result("https://example.test/0", "rendered", html="<b>body</b>", text="body")
        await spill_result(store, "r-probe", 0, result, include_html=True, include_text=True)
        out = await store.aload_ordered("r-probe", policy=UNRESTRICTED_HOST_POLICY)
        assert out[0].html == "<b>body</b>"
        assert out[0].text == "body"
    finally:
        store.close()


async def test_include_html_false_strips_text_whatever_the_text_knob(tmp_path):
    """The html arm already clears text; include_text=True does not resurrect it."""
    store = CrawlSpillStore(tmp_path / "s.db")
    try:
        result = engine_result("https://example.test/0", "rendered", html="<b>body</b>", text="body")
        await spill_result(store, "r-probe", 0, result, include_html=False, include_text=True)
        out = await store.aload_ordered("r-probe", policy=UNRESTRICTED_HOST_POLICY)
        assert out[0].html is None
        assert out[0].text is None
    finally:
        store.close()


async def test_markdown_survives_every_stripping_arm(tmp_path):
    """Markdown is its own field: no html/text knob strips it (owner ruling)."""
    store = CrawlSpillStore(tmp_path / "s.db")
    try:
        result = engine_result(
            "https://example.test/0", "rendered", html="<b>body</b>", text="body", markdown="# body"
        )
        await spill_result(store, "r-probe", 0, result, include_html=False, include_text=False)
        out = await store.aload_ordered("r-probe", policy=UNRESTRICTED_HOST_POLICY)
        assert out[0].markdown == "# body"
    finally:
        store.close()


async def test_include_html_true_keeps_the_full_payload(tmp_path):
    """include_html=True preserves the result; no stripping at the door."""
    store = CrawlSpillStore(tmp_path / "s.db")
    try:
        result = engine_result("https://example.test/0", "rendered", html="<b>body</b>", text="body")
        await spill_result(store, "r-probe", 0, result, include_html=True)
        out = await store.aload_ordered("r-probe", policy=UNRESTRICTED_HOST_POLICY)
        assert out[0].html == "<b>body</b>"
        assert out[0].text == "body"
    finally:
        store.close()


async def test_over_cap_payload_is_refused_before_persistence(tmp_path):
    """The door does not bypass the store's byte cap: over-cap refuses."""
    store = CrawlSpillStore(tmp_path / "spills.db", max_payload_bytes=1)
    try:
        result = engine_result("https://example.test/0", "rendered", html="x" * 100, text="x" * 100)
        with pytest.raises(PayloadTooLargeError):
            await spill_result(store, "r-probe", 0, result, include_html=True)
    finally:
        store.close()
