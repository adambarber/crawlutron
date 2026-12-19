"""Owns SSRF validation and DNS resolution.

The safety decisions and pinned primitives over a hostname: public-only IP check,
the fresh pin, the saturation gate and the resolver wait budget.
"""

from __future__ import annotations

import asyncio
import concurrent.futures
import socket
import threading
from collections.abc import Callable

from crawlutron.runtime import process_state
from crawlutron.runtime.resource_budget import dns_worker_count
from crawlutron.safety.validation import is_public_ip_value
from safe_url.host_policy import allow_private_targets
from safe_url.normalized_url import NormalizedUrl

__all__ = [
    "DNS_WAIT_SECONDS",
    "DNS_WORKERS",
    "ResolverBudgetExceeded",
    "bounded_addrinfo",
    "bounded_thread_resolve",
    "dns_in_flight_resolves",
    "dns_wait_for",
    "is_private_or_loopback_ip",
    "resolve_and_pin_host",
]


def is_private_or_loopback_ip(ip: str) -> bool:
    """Return whether an address is outside the shared public-target policy."""
    return not is_public_ip_value(ip)


class ResolverBudgetExceeded(TimeoutError):
    """A DNS resolve outlasted the budget derived from the request it serves:
    classifiable as a resolution failure (dns_error), never as a
    navigation one -- the request never got to navigate."""


async def bounded_thread_resolve[T](work: Callable[[], T], *, timeout_seconds: float | None) -> T:
    """Run one blocking resolve off the loop, bounded by the DNS posture; a resolver
    that outlasts the wait raises the classifiable failure. Registered in the SAME
    saturation registry as the sync path (#C10): one chokepoint, every entry point."""
    wait_for = dns_wait_for(timeout_seconds)
    # The CONCURRENT future is what stays undone until the worker thread returns
    # (the asyncio wrapper is cancelled by the wait timeout).
    concurrent_future = _submit_dns(work)
    future = asyncio.wrap_future(concurrent_future)
    try:
        return await asyncio.wait_for(future, timeout=wait_for)
    except TimeoutError:
        concurrent_future.cancel()
        raise ResolverBudgetExceeded(f"DNS resolution exceeded the {wait_for:.1f}s budget") from None


# A RUNNING getaddrinfo cannot be cancelled, so a hostile resolver can occupy
# every worker and hold the request path hostage (#C10) -- refusals stay fast.
_DnsFuture = concurrent.futures.Future | asyncio.Future
_dns_futures: set[_DnsFuture] = set()
_DNS_LOCK = threading.Lock()
_dns_pending = 0  # Accounting reads/writes run under _DNS_LOCK; submits stay outside it.

# Dedicated thread pool for blocking DNS: width follows the CPU allowance (four per
# core within [4, 32]) so a big host resolves more and a container does not spawn 32.
DNS_WORKERS = dns_worker_count()
_DNS_EXECUTOR = concurrent.futures.ThreadPoolExecutor(
    max_workers=DNS_WORKERS, thread_name_prefix="dns-resolve"
)


def _submit_dns[T](work: Callable[[], T]) -> concurrent.futures.Future[T]:
    """Reserve a slot under the lock, submit outside it, then register or roll back.

    Reserving before submit closes the check-then-submit window; the lock is not
    held across submit so a racing caller refuses fast instead of waiting.
    """
    global _dns_pending
    with _DNS_LOCK:
        if len(_dns_futures) + _dns_pending >= DNS_WORKERS:
            raise ResolverBudgetExceeded(
                f"DNS resolver saturated ({DNS_WORKERS} workers busy); refusing to queue"
            )
        _dns_pending += 1
    try:
        future = _DNS_EXECUTOR.submit(work)
    except BaseException:
        with _DNS_LOCK:
            _dns_pending -= 1
        raise
    with _DNS_LOCK:
        _dns_pending -= 1
        _dns_futures.add(future)

    def _discarded(_completed: _DnsFuture) -> None:
        with _DNS_LOCK:
            _dns_futures.discard(future)

    future.add_done_callback(_discarded)
    return future


def bounded_addrinfo(hostname: str) -> list[str]:
    """One getaddrinfo on the shared DNS executor, bounded by the DNS posture: a
    resolve that outlasts the budget raises the classifiable ResolverBudgetExceeded
    instead of waiting unbounded on the caller's thread. Saturated => refuse fast (#C10)."""
    wait_for = dns_wait_for(None)
    future = _submit_dns(lambda: socket.getaddrinfo(hostname, None))
    try:
        done, _ = concurrent.futures.wait({future}, timeout=wait_for)
    except BaseException:
        # Cancel a queued future; a running resolver stays counted until it completes.
        future.cancel()
        raise
    if not done:
        future.cancel()
        raise ResolverBudgetExceeded(f"DNS resolution exceeded the {wait_for:.1f}s budget") from None
    # The sockaddr slot is ``str | int | None`` (AF_INET6 scope id), but a resolved
    # address is always a string here; coerce so the list[str] contract holds.
    return [str(entry[4][0]) for entry in future.result()]


# The pin resolves fresh: the connect is pinned to the returned IP, so a stale
# answer could not survive to the dial.
def _public_verdict(hostname: str, ips: list[str]) -> None:
    """The one public-only law over a resolved answer: any private member
    raises the shared refusal. The pin reads this, and nothing else may fork it."""
    for ip in ips:
        if not is_public_ip_value(ip):
            raise ValueError(
                f"SSRF protection: hostname {hostname} resolves to private/loopback IP {ip}"
            ) from None


def _resolve_or_refuse(hostname: str) -> list[str]:
    """One fresh resolve with the shared fail-closed fault law."""
    try:
        return bounded_addrinfo(hostname)
    except (socket.gaierror, socket.herror, OSError, TimeoutError):
        # Any OS resolver fault (gaierror, herror, a degraded resolver's timeout/OSError)
        # is not a valid public target: fail closed, never reach loopback via the pin.
        raise ValueError(f"SSRF protection: cannot resolve hostname {hostname}") from None


def resolve_and_pin_host(url: NormalizedUrl) -> tuple[str, str]:
    """Resolve the host once and pin the resulting IP, connecting to that exact IP
    to defeat DNS-rebinding TOCTOU SSRF. Fails closed; ONE verdict per hostname --
    a mixed public/private answer set is refused, matching the browser ruling."""

    hostname = url.host
    if allow_private_targets():
        # Local-dev escape hatch: bypass resolution, connect to the real hostname.
        return hostname, hostname
    # Resolve fresh every call: the pin governs the connection, so a rebind
    # between validation and dial cannot bypass it.
    ips = _resolve_or_refuse(hostname)
    if not ips:
        raise ValueError(f"SSRF protection: hostname {hostname} has no public IP")
    _public_verdict(hostname, ips)
    return hostname, ips[0]


def _reset() -> None:
    """Drop every live DNS resolution so state does not cross test boundaries."""
    with _DNS_LOCK:
        futures = tuple(_dns_futures)
        _dns_futures.clear()
    for future in futures:
        future.cancel()


def _has() -> bool:
    """Whether any live DNS future or reserved slot exists now."""
    with _DNS_LOCK:
        return bool(_dns_futures) or bool(_dns_pending)


process_state.register(__name__, _reset, _has)


def dns_in_flight_resolves() -> int:
    """Public door over the saturation accounting: live resolver workers now.

    Tests drive saturation through the real resolve door (a parked getaddrinfo,
    see tests._transport_doubles.ParkedResolver); this door only observes.
    """
    # The callback may discard from the completing thread, so account under the lock.
    with _DNS_LOCK:
        return sum(1 for f in _dns_futures if not f.done())


# The DNS wait posture: the ceiling on the resolver wait, derived from
# the request's budget by ``dns_wait_for`` so a tight request tightens it.
DNS_WAIT_SECONDS = 5.0


def dns_wait_for(timeout_seconds: float | None) -> float:
    """The resolver wait for a request with ``timeout_seconds`` of budget:
    the request's own budget when it is the tighter one, else the DNS posture."""
    if timeout_seconds is None:
        return DNS_WAIT_SECONDS
    return min(max(0.1, float(timeout_seconds)), DNS_WAIT_SECONDS)
