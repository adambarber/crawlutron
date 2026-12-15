"""The host-loopback crawl clients the runtime proof drives (#2285 split)."""

from __future__ import annotations

import http.client
import json
import time
from dataclasses import dataclass

from tests.ci._egress_health import POLL_INTERVAL_SECONDS


@dataclass
class HTTPResult:
    """Subprocess-shaped result from a bounded host loopback HTTP call."""

    returncode: int
    stdout: str
    stderr: str


@dataclass
class CrawlArtifact:
    """Single crawl artifact shared by both success tests."""

    request_id: str
    result_url: str
    content: str
    host_header: str
    success_marker: str


def http_request(
    host_port: int, path: str, payload: dict[str, object] | None = None, *, timeout: float = 10.0
) -> HTTPResult:
    """Issue one bounded host-loopback request through the API ingress relay."""
    body = json.dumps(payload).encode("utf-8") if payload is not None else None
    headers = {"Content-Type": "application/json"} if body is not None else {}
    connection = http.client.HTTPConnection("127.0.0.1", host_port, timeout=timeout)
    try:
        connection.request("POST" if body is not None else "GET", path, body=body, headers=headers)
        response = connection.getresponse()
        status = response.status
        return HTTPResult(0 if 200 <= status < 300 else status, response.read().decode("utf-8"), "")
    except OSError as exc:
        return HTTPResult(1, "", str(exc))
    finally:
        connection.close()


def crawl_via_api(host_port: int, url: str) -> HTTPResult:
    """Submit an async crawl through the real host loopback ingress path."""
    # async_mode makes the POST return 202 CrawlAccepted with a status_url.
    return http_request(host_port, "/v1/crawl", {"url": url, "async_mode": True})


def poll_crawl_result(host_port: int, request_id: str, deadline: float) -> dict[str, object] | None:
    """Poll for crawl job completion until deadline. Returns result dict or None if timeout."""
    while time.monotonic() < deadline:
        status_result = http_request(host_port, f"/v1/crawl/{request_id}")
        if status_result.returncode == 0:
            try:
                raw_data = json.loads(status_result.stdout.strip())
            except json.JSONDecodeError:
                time.sleep(POLL_INTERVAL_SECONDS)
                continue
            # Validate actual REST contract fields
            if "results" in raw_data and raw_data["results"]:
                return raw_data
            # Terminal failure/refusal - raise immediately with full payload
            if raw_data.get("success") is False and "error" in raw_data:
                raise AssertionError(f"Crawl job failed: {raw_data}")
        time.sleep(POLL_INTERVAL_SECONDS)
    return None


def validate_rest_contract(response_data: dict[str, object]) -> None:
    """Validate the actual REST contract for crawl submission response."""
    request_id = response_data.get("request_id")
    assert request_id, f"No request_id in response: {response_data}"
    assert isinstance(request_id, str) and request_id, "request_id must be a nonempty string"
    status = response_data.get("status")
    assert status == "accepted", f"Expected status 'accepted', got: {status}"
    status_url = response_data.get("status_url")
    assert status_url, f"No status_url in response: {response_data}"
    # HTTP failures fail with the response body; terminal job failures raise with the payload


def extract_crawl_artifact(status_data: dict[str, object]) -> CrawlArtifact:
    """Extract and validate the crawl artifact from completed status data."""
    assert "results" in status_data and status_data["results"], "No results in status data"
    results = status_data["results"]
    assert isinstance(results, list), "results must be a list"
    result = results[0]
    assert isinstance(result, dict), "result must be a dict"

    # Validate result fields have expected types
    result_url = result.get("original_url", "")
    assert isinstance(result_url, str), "result.original_url must be a string"
    content = result.get("markdown", "") or result.get("text", "") or result.get("html", "")
    assert isinstance(content, str), "result content must be a string"

    # Production renders the origin body as plain "key: value" lines in result.text.
    content_data: dict[str, str] = {}
    for line in content.splitlines():
        key, separator, value = line.partition(":")
        if separator:
            content_data[key.strip()] = value.strip()

    success_marker = content_data.get("success_marker", "")
    assert success_marker, f"No success_marker in content: {content_data}"
    assert isinstance(success_marker, str), "success_marker must be a string"

    host_header = content_data.get("host_header", "")
    assert isinstance(host_header, str), "host_header must be a string"

    request_id = status_data.get("request_id", "")
    assert isinstance(request_id, str), "request_id must be a string"
    assert request_id, "No request_id in status data"

    return CrawlArtifact(
        request_id=request_id,
        result_url=result_url,
        content=content,
        host_header=host_header,
        success_marker=success_marker,
    )
