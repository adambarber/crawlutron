"""Shared primitives for the automated pull-request review contract."""

from __future__ import annotations

import json as _json
from pathlib import Path as _Path
from typing import Final

import httpx as _httpx

from tests._support._review_contract import (
    ProbeArtifact,
    ProbeResultRecord,
    probe_argv,
    probe_duration_ms,
    probe_exit_code,
    probe_name,
    probe_stderr_path,
    probe_stderr_sha256,
    probe_stdout_path,
    probe_stdout_sha256,
)

__all__ = [
    "GITHUB_API_URL",
    "REPO_ROOT",
    "ProbeResultRecord",
    "as_mapping",
    "as_probe_result_record",
    "error_text",
    "http_get",
    "http_get_text",
    "http_post",
    "load_json_object",
    "non_empty_string",
    "probe_argv",
    "probe_duration_ms",
    "probe_exit_code",
    "probe_name",
    "probe_stderr_path",
    "probe_stderr_sha256",
    "probe_stdout_path",
    "probe_stdout_sha256",
    "validate_probe_artifact",
]

REPO_ROOT: Final[_Path] = _Path(__file__).resolve().parents[1]
GITHUB_API_URL: Final[str] = "https://api.github.com"


def as_mapping(value: object, label: str) -> dict[str, object]:
    """Narrow a decoded value to a string-keyed mapping."""
    if not isinstance(value, dict):
        raise ValueError(f"{label} must be an object")
    result: dict[str, object] = {}
    for key, item in value.items():
        if not isinstance(key, str):
            raise ValueError(f"{label} keys must be strings")
        result[key] = item
    return result


def non_empty_string(value: object, label: str) -> str:
    """Require a non-empty string value."""
    if not isinstance(value, str) or not value.strip():
        raise ValueError(f"{label} must be a non-empty string")
    return value


def load_json_object(path: _Path, label: str) -> dict[str, object]:
    """Load a JSON object from a file."""
    try:
        value = _json.loads(path.read_text(encoding="utf-8"))
    except (OSError, _json.JSONDecodeError) as error:
        raise ValueError(f"{label} is not valid JSON: {error}") from error
    return as_mapping(value, label)


def _request(
    method: str,
    url: str,
    headers: dict[str, str],
    timeout: float,
    payload: dict[str, object] | None = None,
) -> tuple[int, _httpx.Response | None, str]:
    """Perform one bounded HTTP request without following redirects."""
    try:
        if method == "POST":
            if payload is None:
                raise ValueError("POST requests require a JSON payload")
            response = _httpx.post(
                url,
                json=payload,
                headers=headers,
                timeout=timeout,
                follow_redirects=False,
            )
        else:
            response = _httpx.get(
                url,
                headers=headers,
                timeout=timeout,
                follow_redirects=False,
            )
    except _httpx.HTTPError as error:
        return 0, None, str(error)
    return response.status_code, response, ""


def _decode_json(
    status: int,
    response: _httpx.Response | None,
    transport_error: str,
) -> tuple[int, object]:
    """Decode a JSON response while preserving transport errors."""
    if response is None:
        return status, {"error": transport_error}
    try:
        body: object = response.json()
    except ValueError as error:
        return status, {"error": f"invalid JSON response: {error}"}
    return status, body


def http_post(
    url: str,
    payload: dict[str, object],
    headers: dict[str, str],
    timeout: float,
) -> tuple[int, object]:
    """POST JSON and return the status plus decoded response."""
    status, response, transport_error = _request("POST", url, headers, timeout, payload)
    return _decode_json(status, response, transport_error)


def http_get(url: str, headers: dict[str, str], timeout: float) -> tuple[int, object]:
    """GET JSON and return the status plus decoded response."""
    status, response, transport_error = _request("GET", url, headers, timeout)
    return _decode_json(status, response, transport_error)


def http_get_text(
    url: str,
    headers: dict[str, str],
    timeout: float,
) -> tuple[int, str, str]:
    """GET text and return the status, body, and transport error."""
    status, response, transport_error = _request("GET", url, headers, timeout)
    if response is None:
        return status, "", transport_error
    return status, response.text, ""


def error_text(body: object) -> str:
    """Render a bounded error message from a JSON response."""
    if isinstance(body, dict):
        error = body.get("error")
        if isinstance(error, str):
            return error[:2_000]
    return str(body)[:2_000]


def validate_probe_artifact(name: str, artifact: object) -> ProbeArtifact:
    """Validate the complete envelope emitted by one review probe."""
    try:
        validated = ProbeArtifact.model_validate(artifact)
    except ValueError as error:
        raise ValueError(f"probe artifact {name}: {error}") from error
    if validated.name != name:
        raise ValueError(f"probe artifact name does not match: {name}")
    if validated.result.name != name:
        raise ValueError(f"probe result name does not match: {name}")
    return validated


def as_probe_result_record(value: object, label: str) -> ProbeResultRecord:
    """Validate and narrow a value to a ProbeResultRecord."""
    try:
        return ProbeResultRecord.model_validate(value)
    except ValueError as error:
        raise ValueError(f"{label}: {error}") from error
