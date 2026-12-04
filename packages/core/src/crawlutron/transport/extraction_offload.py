"""The one offloop door for crawlutron_extract.extract(): a bounded, deadline-cut hop.

A timed-out parse keeps its capacity until its thread ends; wall-consumer, the
acquire ceiling is a monotonic bound, not domain-pressure state (#1672).
"""

from __future__ import annotations

import asyncio
import logging
import threading
import time
from collections.abc import Callable
from typing import Protocol

import crawlutron_extract
from crawlutron.config.settings_cache import get_cached_settings
from crawlutron.runtime import process_state
from crawlutron.runtime.pool import ThreadPool, bounded_executor
from crawlutron.runtime.resource_budget import document_extraction_concurrency
from crawlutron_extract import DEFAULT_LIMITS, Extraction, Quality
from crawlutron_extract.limits import ExtractLimits

__all__ = [
    "EXTRACTION_ADMISSION_FLAG",
    "EXTRACTION_DEADLINE_FLAG",
    "DocumentSlot",
    "document_extraction_in_flight",
    "extract_metadata_off_loop_sync",
    "extract_off_loop",
    "extract_off_loop_sync",
    "reserve_document_slot",
]

_logger = logging.getLogger(__name__)

#: Flag on the refusal a saturated document gate produces at its acquire ceiling.
EXTRACTION_ADMISSION_FLAG = "extraction_admission_timeout"

#: Flag on the refusal a breached document deadline produces.
EXTRACTION_DEADLINE_FLAG = "extraction_deadline_exceeded"

#: How long a parked admission wait sleeps before re-checking a saturated gate.
_ADMISSION_POLL_SECONDS = 0.02


class _Gate:
    """Counting admission over parses, plus how many parses are live right now."""

    def __init__(self, capacity: int) -> None:
        self._condition = threading.Condition()
        self._capacity = capacity
        self._free = capacity
        self._in_flight = 0

    def try_acquire(self) -> bool:
        """Take one slot if the gate has one free; ``False`` took nothing."""
        with self._condition:
            if self._free == 0:
                return False
            self._free -= 1
            return True

    def acquire_within(self, ceiling: float) -> bool:
        """Take one slot, giving up once ``ceiling`` seconds pass without one."""
        with self._condition:
            if not self._condition.wait_for(lambda: self._free > 0, timeout=max(ceiling, 0.0)):
                return False
            self._free -= 1
            return True

    def release(self) -> None:
        """Return one slot, never more than the gate handed out."""
        with self._condition:
            self._free = min(self._capacity, self._free + 1)
            self._condition.notify()

    def begin_parse(self) -> None:
        """Record one parse running on a worker thread."""
        with self._condition:
            self._in_flight += 1

    def end_parse(self) -> None:
        """Record one parse's thread reaching its end or its refusal."""
        with self._condition:
            self._in_flight = max(0, self._in_flight - 1)

    def in_flight(self) -> int:
        """Parses running now, whether or not their awaiter is still waiting."""
        with self._condition:
            return self._in_flight

    def has_state(self) -> bool:
        """Whether any slot is spent or any parse is live."""
        with self._condition:
            return self._free != self._capacity or self._in_flight > 0

    def reset(self) -> None:
        """Drop counters between scenarios; a running thread may still end later."""
        with self._condition:
            self._free = self._capacity
            self._in_flight = 0


#: Parses at once: the one derivation the gate and its pool are sized from.
_CONCURRENCY = document_extraction_concurrency()

#: One admission slot per concurrent parse.
_GATE = _Gate(_CONCURRENCY)

#: The parse pool, so an abandoned parse never starves the shared default executor.
_EXECUTOR = bounded_executor(_CONCURRENCY, thread_name_prefix="doc-parse")


#: HTML metadata parses are the same cost class but the hot path, so they get their
#: own pool: an abandoned document parse can never queue a metadata parse behind it.
_METADATA_EXECUTOR = bounded_executor(_CONCURRENCY, thread_name_prefix="html-meta")


def _registered_reset() -> None:
    _GATE.reset()


def _registered_has_state() -> bool:
    return _GATE.has_state()


process_state.register(__name__, _registered_reset, _registered_has_state)


class DocumentSlot:
    """One admission slot whose release is owned exactly once.

    The reserving coroutine holds it until the parse is handed to a worker; the
    worker then releases it in its ``finally``, so a timed-out parse keeps it.
    """

    __slots__ = ("_gate", "_lock", "_released")

    def __init__(self, gate: _Gate) -> None:
        self._gate = gate
        self._lock = threading.Lock()
        self._released = False

    def release(self) -> None:
        """Return this slot to the gate, at most once."""
        with self._lock:
            if self._released:
                return
            self._released = True
        self._gate.release()


async def reserve_document_slot() -> DocumentSlot | None:
    """Take one admission slot; a saturated gate gives up at the operator's ceiling."""
    ceiling = _admission_ceiling()
    expires = time.monotonic() + max(ceiling, 0.0)
    while not _GATE.try_acquire():
        if time.monotonic() >= expires:
            _admission_denied(ceiling)
            return None
        await asyncio.sleep(_ADMISSION_POLL_SECONDS)
    return DocumentSlot(_GATE)


def _reserve_slot_blocking() -> DocumentSlot | None:
    """The same reservation for a caller already off the loop, bounded the same way."""
    ceiling = _admission_ceiling()
    if not _GATE.acquire_within(ceiling):
        _admission_denied(ceiling)
        return None
    return DocumentSlot(_GATE)


def document_extraction_in_flight() -> int:
    """Parses running now: a wedged document reads above zero after its refusal."""
    return _GATE.in_flight()


def _deadline_seconds(explicit: float | None) -> float:
    """The caller's deadline, else the operator knob the process was started with."""
    return float(explicit if explicit is not None else get_cached_settings().extraction_doc_timeout)


def _admission_ceiling() -> float:
    """The operator's bound on waiting for a document slot; non-positive never queues."""
    return float(get_cached_settings().extraction_doc_acquire_timeout)


def _admission_denied(ceiling: float) -> None:
    """Declare the refusal in the log, so no caller's degradation stays silent."""
    _logger.warning("%s: no document slot within %.3g s", EXTRACTION_ADMISSION_FLAG, ceiling)


def _refusal(flag: str) -> Extraction:
    """The refusal a breached bound yields: empty, failed, and named by its flag."""
    return Extraction(quality=Quality.FAILED, flags=[flag], metadata={"refusal": flag})


def _deadline_refusal() -> Extraction:
    """The refusal a breached deadline yields: empty, failed, and named."""
    return _refusal(EXTRACTION_DEADLINE_FLAG)


def _admission_refusal() -> Extraction:
    """The refusal a saturated gate yields at its ceiling: empty, failed, and named."""
    return _refusal(EXTRACTION_ADMISSION_FLAG)


def _parse_owned(
    payload: bytes,
    content_type: str,
    url: str | None,
    limits: ExtractLimits,
    slot: DocumentSlot | None,
) -> Extraction:
    """The worker body: the parse and its slot both end when this thread ends."""
    _GATE.begin_parse()
    try:
        return crawlutron_extract.extract(payload, content_type, url=url, limits=limits)
    finally:
        _GATE.end_parse()
        if slot is not None:
            slot.release()


class _Settled(Protocol):
    """The settledness a submitted work item reports, sync or async."""

    def done(self) -> bool: ...

    def cancelled(self) -> bool: ...

    def exception(self) -> BaseException | None: ...


def _worker_timeout(future: _Settled) -> TimeoutError | None:
    """The worker's own TimeoutError when it finished with one, else ``None``.

    A wait that expired leaves the work live; a worker that raised TimeoutError
    left it finished. Output content separates our bound from the worker's.
    """
    if future.cancelled() or not future.done():
        return None
    error = future.exception()
    return error if isinstance(error, TimeoutError) else None


def _bounded_outcome(future: _Settled) -> Extraction:
    """A timeout is the worker's own when it raised it; otherwise it is our bound."""
    worker_failure = _worker_timeout(future)
    if worker_failure is not None:
        raise worker_failure
    _logger.warning("document extraction breached its deadline; refusing the parse")
    return _deadline_refusal()


def _bounded_timeout(explicit: float | None) -> tuple[float, Extraction | None]:
    """The deadline, or the refusal a non-positive one yields and its log line."""
    timeout = _deadline_seconds(explicit)
    if timeout <= 0:
        _logger.warning("document extraction refused: a non-positive deadline")
        return timeout, _deadline_refusal()
    return timeout, None


async def extract_off_loop(
    payload: bytes,
    content_type: str,
    *,
    url: str | None = None,
    limits: ExtractLimits = DEFAULT_LIMITS,
    deadline_seconds: float | None = None,
    slot: DocumentSlot | None = None,
) -> Extraction:
    """Parse one body off the loop under the document deadline; the slot is the worker's."""
    timeout, refusal = _bounded_timeout(deadline_seconds)
    if refusal is not None:
        if slot is not None:
            slot.release()
        return refusal
    loop = asyncio.get_running_loop()
    try:
        submitted = loop.run_in_executor(_EXECUTOR, _parse_owned, payload, content_type, url, limits, slot)
    except BaseException:
        if slot is not None:
            slot.release()
        raise
    future: asyncio.Future[Extraction] = submitted
    try:
        return await asyncio.wait_for(asyncio.shield(future), timeout=timeout)
    except TimeoutError:
        return _bounded_outcome(future)


def _metadata_parse(payload: bytes, content_type: str, url: str | None, limits: ExtractLimits) -> Extraction:
    """The metadata worker body: the same bounded parse, on the metadata thread."""
    return crawlutron_extract.extract(payload, content_type, url=url, limits=limits)


def _submit_bounded(
    executor: ThreadPool,
    worker: Callable[[], Extraction],
    *,
    timeout: float | None,
    slot: DocumentSlot | None = None,
) -> Extraction:
    """Submit one parse off the loop and wait at most ``timeout``; a slot releases on failure."""
    try:
        future = executor.submit(worker)
    except BaseException:
        if slot is not None:
            slot.release()
        raise
    try:
        return future.result(timeout=timeout)
    except TimeoutError:
        return _bounded_outcome(future)


def extract_metadata_off_loop_sync(
    payload: bytes,
    content_type: str,
    url: str | None = None,
    *,
    limits: ExtractLimits = DEFAULT_LIMITS,
) -> Extraction:
    """Parse one markup body on the metadata pool: no document slot, no document knob.

    Its own pool bounds it, so an abandoned document parse never queues the hot path;
    no deadline reaches it, so a hostile document deadline cannot empty HTML.
    """
    return _submit_bounded(
        _METADATA_EXECUTOR,
        lambda: _metadata_parse(payload, content_type, url, limits),
        timeout=None,
    )


def extract_off_loop_sync(
    payload: bytes,
    content_type: str,
    url: str | None = None,
    *,
    limits: ExtractLimits = DEFAULT_LIMITS,
    deadline_seconds: float | None = None,
) -> Extraction:
    """The sync door for a caller already off the loop: same pool, slot and deadline."""
    timeout, refusal = _bounded_timeout(deadline_seconds)
    if refusal is not None:
        return refusal
    slot = _reserve_slot_blocking()
    if slot is None:
        return _admission_refusal()
    return _submit_bounded(
        _EXECUTOR,
        lambda: _parse_owned(payload, content_type, url, limits, slot),
        timeout=timeout,
        slot=slot,
    )
