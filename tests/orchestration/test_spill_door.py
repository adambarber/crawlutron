"""One spill door: the None contract plus conditional body stripping live here,
and every spill writer delegates to it (#1577)."""

from __future__ import annotations

from contextlib import contextmanager

import pytest

from crawlutron.orchestration.admission_stall import spill_result
from crawlutron.storage.result_store import CrawlSpillStore, PayloadTooLargeError
from tests._policy_factories import UNRESTRICTED_HOST_POLICY
from tests._result_builders import engine_result


@contextmanager
def _spill_store(tmp_path, **kwargs):
    store = CrawlSpillStore(tmp_path / "s.db", **kwargs)
    try:
        yield store
    finally:
        store.close()


async def _spilled(tmp_path, *, result=None, **kwargs):
    with _spill_store(tmp_path) as store:
        result = result or engine_result(
            "https://example.test/0", "rendered", html="<b>body</b>", text="body"
        )
        await spill_result(store, "r-probe", 0, result, **kwargs)
        return await store.aload_ordered("r-probe", policy=UNRESTRICTED_HOST_POLICY)


async def test_none_spill_drops_the_result_without_a_put():
    """A None spill is a no-op: the door drops the result and raises nothing."""
    result = engine_result("https://example.test/0", "rendered")
    await spill_result(None, "r-probe", 0, result, include_html=True)


async def test_include_html_false_strips_html_and_text(tmp_path):
    """include_html=False strips html and text before the write; the door owns it."""
    out = await _spilled(tmp_path, include_html=False)
    assert out[0].html is None
    assert out[0].text is None


async def test_include_text_false_strips_text_and_keeps_html(tmp_path):
    """include_text=False clears text alone: each knob owns its field.

    The html knob survives, so this is the arm where only the text knob can
    strip text -- a config combining include_html=true with include_text=false.
    """
    out = await _spilled(tmp_path, include_html=True, include_text=False)
    assert out[0].html == "<b>body</b>"
    assert out[0].text is None


async def test_include_text_true_keeps_text(tmp_path):
    """Quiet row: include_text=True leaves the text field alone."""
    out = await _spilled(tmp_path, include_html=True, include_text=True)
    assert out[0].html == "<b>body</b>"
    assert out[0].text == "body"


async def test_include_html_false_strips_text_whatever_the_text_knob(tmp_path):
    """The html arm already clears text; include_text=True does not resurrect it."""
    out = await _spilled(tmp_path, include_html=False, include_text=True)
    assert out[0].html is None
    assert out[0].text is None


async def test_markdown_survives_every_stripping_arm(tmp_path):
    """Markdown is its own field: no html/text knob strips it (owner ruling)."""
    result = engine_result(
        "https://example.test/0", "rendered", html="<b>body</b>", text="body", markdown="# body"
    )
    out = await _spilled(tmp_path, result=result, include_html=False, include_text=False)
    assert out[0].markdown == "# body"


async def test_include_html_true_keeps_the_full_payload(tmp_path):
    """include_html=True preserves the result; no stripping at the door."""
    out = await _spilled(tmp_path, include_html=True)
    assert out[0].html == "<b>body</b>"
    assert out[0].text == "body"


async def test_over_cap_payload_is_refused_before_persistence(tmp_path):
    """The door does not bypass the store's byte cap: over-cap refuses."""
    with _spill_store(tmp_path, max_payload_bytes=1) as store:
        result = engine_result("https://example.test/0", "rendered", html="x" * 100, text="x" * 100)
        with pytest.raises(PayloadTooLargeError):
            await spill_result(store, "r-probe", 0, result, include_html=True)
