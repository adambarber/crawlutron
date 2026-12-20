"""DNS-resolver assertion helpers for the resolution and pinning tests."""

import asyncio
import functools
import inspect
import json
from collections.abc import Iterable
from contextlib import contextmanager
from pathlib import Path
from types import ModuleType

import pytest

from crawlutron.models.json_value import JsonValue
from tests.chokepoint_paths import REPO_ROOT


def set_optional_env(monkeypatch, name: str, value: str | None) -> None:
    if value is None:
        monkeypatch.delenv(name, raising=False)
    else:
        monkeypatch.setenv(name, value)


def block_private_targets(monkeypatch) -> None:
    monkeypatch.setenv("CRAWLUTRON_ALLOW_PRIVATE_TARGETS", "0")


@contextmanager
def host_resolves_to(monkeypatch, ip: str, *, resolver=None):
    """The precondition for a resolution-dependent SSRF verdict: ``name`` resolves to ``ip``.

    ``resolver`` replaces the whole ``getaddrinfo`` (a mixed-answer pin); a plain
    ``ip`` pins every answer to that single address.
    """
    import socket
    from unittest.mock import patch

    block_private_targets(monkeypatch)
    resolved: list[str] = []

    def _getaddrinfo(host, *args, **kwargs):
        resolved.append(host)
        if resolver is not None:
            return resolver(host, *args, **kwargs)
        return [(socket.AF_INET, socket.SOCK_STREAM, 6, "", (ip, 80))]

    with patch("socket.getaddrinfo", side_effect=_getaddrinfo):
        yield resolved


def resolves_in_sequence(monkeypatch, *ips: str) -> list[str]:
    """A fresh-resolve stub answering with ``ips`` in order (the last repeats), recording every host it was
    asked for. The browser stability check (#540) is a verdict over CONSECUTIVE fresh answers, so the stub
    hands out a scripted sequence rather than one pinned IP: answer n goes to lookup n.
    """
    import socket

    block_private_targets(monkeypatch)
    asked: list[str] = []

    def _getaddrinfo(host, *args, **kwargs):
        asked.append(host)
        ip = ips[min(len(asked) - 1, len(ips) - 1)]
        return [(socket.AF_INET, socket.SOCK_STREAM, 6, "", (ip, 0))]

    monkeypatch.setattr(socket, "getaddrinfo", _getaddrinfo)
    return asked


def assert_dns_pinning_uses_first_resolution(monkeypatch, rebound_ip, public_ip="93.184.216.34") -> None:
    import socket
    from unittest.mock import patch

    from crawlutron.transport.pinned_dns import resolve_and_pin_host

    block_private_targets(monkeypatch)
    calls = []

    def fake_getaddrinfo(host, *a, **k):
        calls.append(host)
        if len(calls) == 1:
            return [(socket.AF_INET, socket.SOCK_STREAM, 6, "", (public_ip, 80))]
        return [(socket.AF_INET, socket.SOCK_STREAM, 6, "", (rebound_ip, 80))]

    from tests._policy_factories import canonical

    with patch("socket.getaddrinfo", side_effect=fake_getaddrinfo):
        _, ip = resolve_and_pin_host(canonical("http://example.com/"))
    assert ip == public_ip
    assert calls == ["example.com"]


def assert_result_success(result, classification: str = "rendered") -> None:
    assert result.status == "success"
    assert result.classification == classification


def _field(result, name: str):
    """Read ``name`` off a wire dict or a result object.

    The endpoint tests read the serialized dict, the strategy tests the result
    object -- one shared assertion instead of two restated spellings.
    """
    return result[name] if isinstance(result, dict) else getattr(result, name)


def wire_results(body: dict[str, JsonValue]) -> list[JsonValue]:
    """The ``results`` list of a crawl envelope, checked to be a list.

    Every endpoint test indexes the first result; narrowing here keeps the
    wire's JsonValue union from reaching each call site."""
    results = body["results"]
    assert isinstance(results, list), body
    return results


def wire_result(body: dict[str, JsonValue], index: int = 0) -> dict[str, JsonValue]:
    """One result of a crawl envelope, checked to be a dict."""
    result = wire_results(body)[index]
    assert isinstance(result, dict), result
    return result


def wire_verdict(body: dict[str, JsonValue], index: int = 0) -> dict[str, JsonValue]:
    """One result of a crawl envelope, or the run's own verdict when it has none.

    Indexing an empty envelope raised ``IndexError``, hiding that the run had
    reported completion: "found nothing" and "the seed died" looked identical.
    """
    assert wire_results(body), f"the run reported completion with no results: {body}"
    return wire_result(body, index)


def wire_dict(value: JsonValue, key: str) -> dict[str, JsonValue]:
    """A dict-valued member of a wire payload, checked so indexing stays honest."""
    assert isinstance(value, dict), (key, value)
    return value


def wire_member(result: dict[str, JsonValue], key: str) -> dict[str, JsonValue]:
    """A result's named sub-dict, checked to be present and a dict.

    Unlike :func:`wire_dict` this names a missing key as such, so a dropped
    diagnostics block fails as an absent contract, not a wrong type."""
    member = result.get(key)
    assert isinstance(member, dict), f"result[{key!r}] missing or not a dict: {result}"
    return member


def assert_result_failed(result, classification: str) -> None:
    """A failed result whose status agrees with the classification table.

    ``status`` is read from production, not restated as ``"failed"``, so a
    classification added as skipped cannot be asserted into "failed".
    """
    from crawlutron.vocabulary.taxonomy import status_for_classification

    assert _field(result, "classification") == classification
    assert _field(result, "status") == status_for_classification(classification)


def assert_pool_unavailable(resp) -> None:
    """A 503 carrying the browser-pool-unavailable envelope.

    Two endpoint tests asserted this shape for two reasons with the same lines
    written out; when the envelope changed, one kept passing on a stale shape.
    """
    assert resp.status_code == 503, resp.status_code
    assert resp.json()["code"] == "browser_pool_unavailable", resp.json()


async def poll_until(predicate, *, timeout: float = 10.0, interval: float = 0.1, message: str | None = None):
    async def _runner() -> bool:
        loop = asyncio.get_running_loop()
        deadline = loop.time() + timeout
        while True:
            value = predicate()
            if inspect.isawaitable(value):
                value = await value
            if value:
                return True
            if loop.time() >= deadline:
                return False
            await asyncio.sleep(interval)

    try:
        ok = await asyncio.wait_for(_runner(), timeout=timeout + 1.0)
    except TimeoutError:
        ok = False
    if not ok:
        pytest.fail(message or f"poll_until timed out after {timeout}s")
    return True


def install_bounded_door_guard(
    monkeypatch, *, extra_modules: Iterable[ModuleType] = ()
) -> list[tuple[tuple[object, ...], dict[str, object]]]:
    """Replace every bounded-regex door entry and loaded project alias with a raiser."""
    import sys

    from safe_url import safe_regex

    calls: list[tuple[tuple[object, ...], dict[str, object]]] = []

    def refuse(*args: object, **kwargs: object) -> None:
        calls.append((args, kwargs))
        raise safe_regex.RegexTimeout("injected: static sitemap scan reached the bounded-regex door")

    original_ids = {id(safe_regex.match_bounded), id(safe_regex.compile_bounded)}
    repo_root = REPO_ROOT.resolve()
    modules: list[ModuleType] = []
    for candidate in list(sys.modules.values()):
        file = getattr(candidate, "__file__", None)
        if not isinstance(file, str):
            continue
        try:
            path = Path(file).resolve()
        except OSError:
            continue
        if path.is_relative_to(repo_root):
            modules.append(candidate)
    modules.extend(extra_modules)
    aliases: list[tuple[ModuleType, str]] = []
    for module in modules:
        for attribute, value in list(vars(module).items()):
            if id(value) in original_ids or (
                attribute in {"match_bounded", "compile_bounded"} and callable(value)
            ):
                aliases.append((module, attribute))
    for module, attribute in aliases:
        monkeypatch.setattr(module, attribute, refuse, raising=False)
    monkeypatch.setattr(safe_regex, "match_bounded", refuse)
    monkeypatch.setattr(safe_regex, "compile_bounded", refuse)
    return calls


def install_to_thread_spy(monkeypatch):
    seen: list[str] = []
    orig = asyncio.to_thread

    async def spy(fn, *args, **kwargs):
        if isinstance(fn, functools.partial):
            seen.append(getattr(fn.func, "__name__", repr(fn.func)))
        elif getattr(fn, "__name__", "") == "<lambda>" and fn.__closure__:
            # A lambda offload wraps the real callee; its name rides the closure.
            seen.extend(
                getattr(cell.cell_contents, "__name__", str(cell.cell_contents)) for cell in fn.__closure__
            )
        else:
            seen.append(getattr(fn, "__name__", repr(fn)))
        return await orig(fn, *args, **kwargs)

    monkeypatch.setattr(asyncio, "to_thread", spy)
    return seen


def provider_results(*items) -> str:
    import json

    return json.dumps({"results": list(items)})


def one_search_result(override_settings, fake_provider_http, **overrides):
    """Pin the provider to Tavily and serve exactly one search result.

    The pairing IS the fixture (provider, key, wire-shaped body); ``overrides``
    tweaks a result field, ``items`` changes the count.
    """
    override_settings(search_provider="tavily", tavily_api_key="test-key")
    result = {"title": "A", "url": "https://example.gov/a", "content": "desc"}
    items = overrides.pop("items", None)
    if items is None:
        result.update(overrides)
        items = (result,)
    fake_provider_http(200, provider_results(*items))


def awaitable_search(provider, query: str, limit: int):
    """Run one provider query to completion from a synchronous test.

    The provider's contract is async; a test that wants its results runs them
    here rather than each test module growing its own copy of this.
    """
    import asyncio

    return asyncio.run(provider.search(query, limit, timeout_seconds=1.0))


def browser_integration_test(func):
    """Mark a test as a real-browser engine-integration; a browser is
    mandatory for this code base. Browser tests run in the test-browser CI
    job, not in the default battery."""
    func = pytest.mark.browser(func)
    return func


async def poll_webhook_delivery(records, *, timeout: float = 10.0, interval: float = 0.1):
    """Wait for exactly one delivered webhook POST and return its body.

    A ``delivered`` event is awaited when present, else the list poll runs; a
    second matching POST is refused. ``timeout`` is the wedge guard.
    """
    delivered_event = getattr(records, "delivered", None)
    if delivered_event is None:
        await poll_until(
            lambda: len(records) == 1,
            timeout=timeout,
            interval=interval,
            message="Webhook not delivered in time",
        )
    else:
        try:
            await asyncio.wait_for(delivered_event.wait(), timeout)
        except TimeoutError as exc:
            raise AssertionError(f"Webhook not delivered in time: no event in {timeout}s") from exc
    if len(records) != 1:
        raise AssertionError(f"expected exactly one delivered webhook POST, saw {len(records)}")
    delivered = records[0]
    if not isinstance(delivered, bytes):
        delivered = delivered.content
    return json.loads(delivered.decode("utf-8"))


async def poll_crawl_completion(
    client,
    request_id: str,
    *,
    timeout: float = 15.0,
    interval: float = 0.1,
    message: str = "Async crawl did not complete in time",
    on_pending=None,
):
    response = None

    async def done() -> bool:
        nonlocal response
        response = await client.get(f"/v1/crawl/{request_id}")
        if response.status_code == 200:
            return True
        if response.status_code == 429:
            pytest.fail(f"{message}: status poll was throttled (429); polls exceeded the anonymous quota")
        if on_pending is not None:
            on_pending(response)
        return False

    await poll_until(done, timeout=timeout, interval=interval, message=message)
    return response


async def accepted_crawl(
    client, payload: dict[str, JsonValue], *, headers: dict[str, str] | None = None
) -> dict[str, JsonValue]:
    """POST a crawl that must be accepted for background execution.

    Asserts the 202/``accepted`` contract once, so a webhook or status-URL test
    is not also the place that re-spells the accept envelope; returns it.
    """
    response = await client.post("/v1/crawl", json=payload, headers=headers)
    assert response.status_code == 202, response.text
    body = response.json()
    assert isinstance(body, dict)
    assert body["status"] == "accepted"
    return body


async def completed_crawl(client, payload: dict[str, JsonValue]) -> dict[str, JsonValue]:
    """POST a crawl that must run synchronously and return its response body.

    The mirror of :func:`accepted_crawl`: 200 with results inline, so a
    single-result test reads ``["results"][0]``, not re-derived codes.
    """
    response = await client.post("/v1/crawl", json=payload)
    assert response.status_code == 200, response.text
    body = response.json()
    assert isinstance(body, dict)
    return body


async def submit_async_crawl(
    client,
    payload: dict[str, JsonValue],
    *,
    timeout: float = 15.0,
    interval: float = 0.1,
    message: str = "Async crawl did not complete in time",
    on_pending=None,
):
    response = await client.post("/v1/crawl", json=payload)
    assert response.status_code == 202, response.text
    request_id = response.json()["request_id"]
    completed = await poll_crawl_completion(
        client,
        request_id,
        timeout=timeout,
        interval=interval,
        message=message,
        on_pending=on_pending,
    )
    return request_id, completed


def search_record_text(record) -> str:
    """Every field of one search log record, flattened for secret-leak assertions."""
    import logging

    return (
        " ".join(str(value) for value in vars(record).values())
        + " "
        + record.getMessage()
        + " "
        + logging.Formatter().format(record)
    )


async def search_completion_record(async_client, caplog, query: str):
    """POST one search under the completion capture and return its completion record."""
    import logging

    with caplog.at_level(logging.INFO, logger="crawlutron.search.endpoint"):
        response = await async_client.post("/v1/search", json={"query": query})
    assert response.status_code == 200
    return next(r for r in caplog.records if r.getMessage() == "search_request_completed")
