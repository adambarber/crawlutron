"""README quickstart curl stays derived from the live crawl route and request model."""

from __future__ import annotations

import asyncio
import json
import re
from urllib.parse import urlparse

import httpx
from fastapi.routing import APIRoute

from crawlutron.models.crawl_request import CrawlRequest
from crawlutron_rest.api.crawl_router import router
from crawlutron_sdk import CrawlRequest as SdkCrawlRequest
from crawlutron_sdk import CrawlutronClient
from tests._walk_primitives import read_file_text
from tests.chokepoint_paths import REPO_ROOT

_CURL = re.compile(r"curl\s+[^\n]*?(https?://[^\s'\"\\]+)")
_BODY = re.compile(r"-d\s+'([^']+)'")


def _readme_text() -> str:
    """The live README, read on every call so a planted edit is seen."""
    return read_file_text(REPO_ROOT / "README.md")


def _quickstart(text: str) -> list[tuple[int, str]]:
    """Numbered lines of the quickstart section, or empty when it is absent."""
    lines = text.splitlines()
    start = next((i for i, line in enumerate(lines) if line.startswith("## Quickstart")), None)
    if start is None:
        return []
    end = next((i for i in range(start + 1, len(lines)) if lines[i].startswith("## ")), len(lines))
    return [(i, lines[i]) for i in range(start, end)]


def _commands(section: list[tuple[int, str]]):
    """Yield (line index, joined command) for each curl command in a section."""
    first = None
    command = ""
    for number, raw in section:
        line = raw.strip()
        if first is None and line.startswith("curl "):
            first, command = number, line
        elif first is not None:
            command += " " + line
        if first is not None and not line.endswith("\\"):
            yield first, command
            first, command = None, ""


def _live_route() -> tuple[str, set[str]]:
    """The path and verbs of the registered crawl handler, not a hand mirror."""
    for route in router.routes:
        if not isinstance(route, APIRoute):
            continue
        if getattr(route.endpoint, "__name__", None) == "crawl":
            return route.path, set(route.methods or ())
    raise AssertionError("the live crawl route is not registered")


def _live_health_route() -> tuple[str, set[str]]:
    """The path and verbs of the registered health handler, not a literal denylist."""
    from crawlutron_rest.discovery.health import create_health_router

    health_router, _ = create_health_router()
    for route in health_router.routes:
        if not isinstance(route, APIRoute):
            continue
        if getattr(route.endpoint, "__name__", None) == "health":
            return route.path, set(route.methods or ())
    raise AssertionError("the live health route is not registered")


def _is_probe(command: str, health_path: str) -> bool:
    """True when a curl command is the liveness probe: GET to the health path, no body."""
    url_match = _CURL.search(command)
    if url_match is None:
        return False
    if urlparse(url_match.group(1)).path != health_path:
        return False
    if "-X POST" in command or "-d " in command or "--data" in command:
        return False
    return True


def _probe_offenders(commands: list[tuple[int, str]], health_path: str) -> list[str]:
    """Probe rules: exactly one GET probe to health path, no body, before the crawl POST."""
    probes = [cmd for _, cmd in commands if _is_probe(cmd, health_path)]
    posts = [cmd for _, cmd in commands if "-X POST" in cmd or "/v1/crawl" in cmd]
    offenders: list[str] = []
    if not probes:
        offenders.append(
            f"README.md: quickstart has no GET probe curl to {health_path} before the crawl POST"
        )
    elif len(probes) > 1:
        offenders.append(
            f"README.md: quickstart has {len(probes)} probe curls to {health_path}; exactly one is required"
        )
    else:
        probe = probes[0]
        if "-d " in probe or "--data" in probe:
            offenders.append(
                f"README.md: probe curl to {health_path} carries a JSON body; the probe must have no body"
            )
        if posts:
            probe_number = next(number for number, cmd in commands if cmd == probe)
            post_number = next(number for number, cmd in commands if cmd == posts[0])
            if probe_number > post_number:
                offenders.append(
                    f"README.md: probe curl to {health_path} is ordered after"
                    " the crawl POST; probe must come first"
                )
    if not posts:
        offenders.append("README.md: quickstart has no crawl POST curl")
    return offenders


def _health_path_offenders(commands: list[tuple[int, str]], health_path: str) -> list[str]:
    """Health-path curls that are not valid probes (e.g. probe with a body)."""
    offenders: list[str] = []
    for number, command in commands:
        url_match = _CURL.search(command)
        if url_match is None:
            continue
        if urlparse(url_match.group(1)).path == health_path and not _is_probe(command, health_path):
            if "-d " in command or "--data" in command:
                offenders.append(
                    f"README.md:{number + 1}: probe curl to {health_path}"
                    " carries a JSON body; the probe must have no body"
                )
    return offenders


def _crawl_offenders(
    commands: list[tuple[int, str]],
    health_path: str,
    live_path: str,
    methods: set[str],
    fields: set[str],
) -> list[str]:
    """Crawl route rules for non-probe curls."""
    offenders: list[str] = []
    for number, command in commands:
        if _is_probe(command, health_path):
            continue
        url_match = _CURL.search(command)
        if url_match is None:
            offenders.append(f"README.md:{number + 1}: curl has no URL to derive")
            continue
        path = urlparse(url_match.group(1)).path
        if path == health_path:
            continue
        if path != live_path:
            offenders.append(f"README.md:{number + 1}: curl path {path!r} != live route {live_path!r}")
        if "POST" not in methods:
            offenders.append(f"README.md:{number + 1}: live route {live_path!r} is not POST")
        body_match = _BODY.search(command)
        if body_match is None:
            offenders.append(f"README.md:{number + 1}: curl has no JSON body to derive")
            continue
        payload = json.loads(body_match.group(1))
        unknown = set(payload) - fields
        if unknown:
            offenders.append(
                f"README.md:{number + 1}: body keys {sorted(unknown)} are not live request fields"
            )
    return offenders


def _offenders(text: str) -> list[str]:
    """Every quickstart curl claim that no longer matches the live contract."""
    section = _quickstart(text)
    if not section:
        return ["README.md: quickstart section is missing"]
    live_path, methods = _live_route()
    health_path, _health_methods = _live_health_route()
    fields = set(CrawlRequest.model_fields)
    commands = list(_commands(section))
    if not commands:
        return ["README.md: quickstart has no curl command"]
    return (
        _probe_offenders(commands, health_path)
        + _health_path_offenders(commands, health_path)
        + _crawl_offenders(commands, health_path, live_path, methods, fields)
    )


def _with_changed_curl(text: str, old: str, new: str) -> str:
    """One curl-command token replaced anywhere in the quickstart section."""
    line = next(row for _, row in _quickstart(text) if old in row)
    return text.replace(line, line.replace(old, new), 1)


def test_readme_quickstart_curl_matches_live_route():
    assert not (failures := _offenders(_readme_text())), "; ".join(failures)


def test_quickstart_contract_bites_a_stale_path():
    stale = _with_changed_curl(_readme_text(), "/v1/crawl", "/v1/crawlx")
    failures = _offenders(stale)
    assert any(
        re.match(r"^README\.md:\d+:", item) and "curl path '/v1/crawlx'" in item for item in failures
    ), failures


def test_quickstart_contract_bites_an_unknown_request_field():
    stale = _with_changed_curl(_readme_text(), '"url"', '"urlz"')
    failures = _offenders(stale)
    assert any(re.match(r"^README\.md:\d+:", item) and "body keys ['urlz']" in item for item in failures), (
        failures
    )


def _probe_index(lines: list[str], health_path: str) -> int | None:
    return next((i for i, raw in enumerate(lines) if "curl" in raw and health_path in raw), None)


def _probe_lines_and_index(text: str) -> tuple[list[str], int | None]:
    lines = text.splitlines()
    return lines, _probe_index(lines, _live_health_route()[0])


def _with_probe_removed(text: str) -> str:
    """Remove the probe curl line from the quickstart section."""
    lines, index = _probe_lines_and_index(text)
    if index is not None:
        return "\n".join(lines[:index] + lines[index + 1 :])
    return text


def _with_probe_misordered(text: str) -> str:
    """Move the probe curl after the complete crawl POST command."""
    health_path = _live_health_route()[0]
    lines = text.splitlines()
    probe_index = _probe_index(lines, health_path)
    assert probe_index is not None
    post_start = next(i for i, raw in enumerate(lines) if "curl" in raw and "-X POST" in raw)
    post_end = post_start
    while post_end + 1 < len(lines) and lines[post_end].rstrip().endswith("\\"):
        post_end += 1
    probe_line = lines.pop(probe_index)
    if probe_index < post_end:
        post_end -= 1
    lines.insert(post_end + 1, probe_line)
    return "\n".join(lines)


def _with_probe_body(text: str) -> str:
    """Add a JSON body to the probe curl line."""
    lines, index = _probe_lines_and_index(text)
    if index is not None:
        lines[index] = lines[index].replace(" > /dev/null", " -d '{}' > /dev/null")
        return "\n".join(lines)
    return text


def test_quickstart_contract_bites_a_missing_probe():
    stale = _with_probe_removed(_readme_text())
    failures = _offenders(stale)
    assert any(re.match(r"^README\.md:", item) and "no GET probe curl" in item for item in failures), failures


def test_quickstart_contract_bites_a_misordered_probe():
    stale = _with_probe_misordered(_readme_text())
    failures = _offenders(stale)
    assert any(
        re.match(r"^README\.md:", item) and "ordered after the crawl POST" in item for item in failures
    ), failures


def test_quickstart_contract_bites_a_probe_with_body():
    stale = _with_probe_body(_readme_text())
    failures = _offenders(stale)
    assert any(re.match(r"^README\.md:", item) and "carries a JSON body" in item for item in failures), (
        failures
    )


def test_documented_sdk_chain_runs_against_the_wire_shape():
    """The README install/construct/submit/poll example runs on the live SDK."""
    section = "\n".join(row for _, row in _quickstart(_readme_text()))
    assert "pip install crawlutron-sdk" in section
    assert "CrawlutronClient()" in section
    assert "client.crawl_async(CrawlRequest(url=" in section
    assert "client.wait_for(accepted.request_id)" in section

    def reply(request: httpx.Request) -> httpx.Response:
        if request.method == "POST":
            return httpx.Response(
                202,
                json={
                    "status": "accepted",
                    "request_id": "crawl_demo",
                    "status_url": "/v1/crawl/crawl_demo",
                },
            )
        return httpx.Response(
            200,
            json={
                "request_id": "crawl_demo",
                "submitted_count": 1,
                "policy_schema_version": "2026-06-23",
                "success": True,
                "results": [],
            },
        )

    transport = httpx.MockTransport(reply)

    async def run():
        async with CrawlutronClient(transport=transport) as client:
            accepted = await client.crawl_async(SdkCrawlRequest(url="https://example.com/"))
            return await client.wait_for(accepted.request_id, poll_interval=0)

    result = asyncio.run(run())
    assert result.success is True
    assert result.submitted_count == 1
