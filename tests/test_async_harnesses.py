"""The loop-failure collector's positive control: a real escape is caught, then restored."""

from __future__ import annotations

import asyncio

from tests._async_harnesses import collected_loop_failures


def _sentinel_handler(_loop: object, _context: object) -> None:
    """A stand-in handler: the loop installs none by default, so ``None`` cannot witness a restore."""


async def test_a_real_callback_escape_is_collected_and_the_handler_restored():
    """A callback raising on the loop lands in the collector, which restores the handler.

    The sentinel witnesses the restore: ``None`` reads as restored, so it cannot; deleting
    the harness's ``set_exception_handler`` line reds this test alone.
    """
    loop = asyncio.get_running_loop()
    before = loop.get_exception_handler()
    loop.set_exception_handler(_sentinel_handler)
    try:
        with collected_loop_failures() as captured:
            loop.call_soon(_raiser)
            # ``Handle._run`` reports the escape synchronously inside this one loop turn.
            await asyncio.sleep(0)
            assert any("a planted callback escape" in repr(context) for context in captured), (
                f"a callback that escaped on the loop was not collected: {captured!r}"
            )
            assert loop.get_exception_handler() is not _sentinel_handler, (
                "the collector never installed its own handler: the sentinel was still reporting"
            )
        assert loop.get_exception_handler() is _sentinel_handler, (
            "the collector left its own handler installed, or reset one this test owns"
        )
    finally:
        loop.set_exception_handler(before)


def _raiser() -> None:
    raise RuntimeError("a planted callback escape")
