"""Raw-byte quiet goldens equal base c8263f92e (after #2482 provenance) on six surfaces."""

from __future__ import annotations

import hashlib
import json
from pathlib import Path

from crawlutron.config.policy_file import load_policy_file
from crawlutron.models.crawl_policy import POLICY_SCHEMA_VERSION
from crawlutron.safety.json_safe import dump_json
from crawlutron.service.response_shaping import (
    EnvelopeOptions,
    abuild_unified_crawl_response,
    arender_response_from_result,
    build_unified_crawl_response,
)
from crawlutron.service.store_shutdown import close_app_stores
from crawlutron.service.unified_shaping import build_unified_result
from tests._app_factory import checked_create_app
from tests._async_harnesses import serve
from tests._log_sink import bare_root_logging
from tests._policy_file_cases import settings_for, write_policy
from tests._render_producer import render_stub_request
from tests._result_builders import engine_result

SHA_A = "a" * 64
QUIET = f'schema_version = "{POLICY_SCHEMA_VERSION}"\n'


def _starlette_json(value: object) -> bytes:
    """Starlette's JSONResponse rendering of a response model (or its dumped mapping)."""
    dump = value.model_dump(mode="json") if hasattr(value, "model_dump") else value
    return json.dumps(dump, ensure_ascii=False, allow_nan=False, indent=None, separators=(",", ":")).encode()


async def _discovery_bytes(tmp: Path, policy_file=None) -> tuple[bytes, bytes]:
    with bare_root_logging():
        app = checked_create_app(settings_for(tmp, global_concurrency="4"), policy_file=policy_file)
    try:
        async with serve(app) as client:
            well = await client.get("/.well-known/crawler-service")
            caps = await client.get("/v1/capabilities")
            assert well.status_code == 200 and caps.status_code == 200
            return well.content, caps.content
    finally:
        await close_app_stores(app)


def _assert_golden(content: bytes, length: int, digest: str, name: str) -> None:
    assert len(content) == length, name
    assert hashlib.sha256(content).hexdigest() == digest, name
    assert b'"policy_file_sha256"' not in content, name


async def test_six_quiet_surfaces_match_the_base_raw_bytes(tmp_path) -> None:
    """Every env-only surface matches base c8263f92e bytes and has no policy key.
    Killer mutant: remove exclude_if so null fields serialize mutant M12.
    """
    well, caps = await _discovery_bytes(tmp_path)
    _assert_golden(
        well, 1509, "a6398fbd09d0d07ed07d6ea4eabc6d57f83de34f1f970de7a40a027a1d4c25aa", "discovery"
    )
    _assert_golden(
        caps, 3918, "1d2b0a27e3d1196723000c1b6cccdff3629856775b389654a29ee48251cffeef", "capabilities"
    )


async def test_quiet_surfaces_match_the_base_raw_bytes(tmp_path) -> None:
    """The crawl sync, async-stored, render, and failure-webhook envelopes stay quiet.
    Killer mutant: remove exclude_if so null fields serialize mutant M12.
    """
    sync = build_unified_crawl_response(
        [engine_result("http://example.com/a", "rendered")],
        options=EnvelopeOptions(
            request_id="req-sync", policy_schema_version=POLICY_SCHEMA_VERSION, success=True
        ),
    )
    _assert_golden(
        _starlette_json(sync),
        1480,
        "1f94189059be6198a30ac51ecbcba1956570836bd7679f9a932753291f840242",
        "crawl-sync",
    )

    async_resp = await abuild_unified_crawl_response(
        [engine_result("http://example.com/a", "rendered")],
        options=EnvelopeOptions(
            request_id="req-async", policy_schema_version=POLICY_SCHEMA_VERSION, success=True
        ),
        adapt=build_unified_result,
    )
    _assert_golden(
        _starlette_json(async_resp.model_dump()),
        1481,
        "97c536c543712a202bd6c985745b6e882af08ff5dc2f1b13b3ed1fab1fb6931a",
        "async-stored",
    )

    envelope = await render_stub_request(
        {"url": "http://127.0.0.1:1/x", "options": {"respect_robots": False}}
    )
    envelope["request_id"] = "req-render"
    render_resp = await arender_response_from_result(envelope)
    _assert_golden(
        _starlette_json(render_resp),
        1713,
        "c073e6cbf12959dfc761c0ae34318ff1484f4c91a201177ef9a54c0a69705e5e",
        "render",
    )

    failure = await abuild_unified_crawl_response(
        [],
        options=EnvelopeOptions(request_id="req-fail", success=False),
        adapt=build_unified_result,
    )
    _assert_golden(
        dump_json(failure.model_dump()).encode("utf-8"),
        183,
        "84c244a0ff2628e62a87d973a038d58e0d70ad1cf3f5013e353526a119497c03",
        "failure-webhook",
    )


async def test_loaded_policy_surfaces_carry_the_exact_sha_on_the_wire(tmp_path) -> None:
    """With a policy loaded each surface carries the exact sha256 on its wire bytes.
    Killer mutant: exclude the field unconditionally even when loaded mutant M21-loaded.
    """
    policy = load_policy_file(write_policy(tmp_path, QUIET))
    expected = policy.sha256
    well, caps = await _discovery_bytes(tmp_path, policy_file=policy)
    marker = f'"policy_file_sha256":"{expected}"'.encode()
    assert marker in well and marker in caps

    sync = build_unified_crawl_response(
        [engine_result("http://example.com/a", "rendered")],
        options=EnvelopeOptions(
            request_id="req-sync",
            policy_schema_version=POLICY_SCHEMA_VERSION,
            policy_file_sha256=expected,
        ),
    )
    assert marker in _starlette_json(sync)
    failure = await abuild_unified_crawl_response(
        [],
        options=EnvelopeOptions(request_id="req-fail", success=False, policy_file_sha256=expected),
        adapt=build_unified_result,
    )
    spaced = f'"policy_file_sha256": "{expected}"'.encode()
    assert spaced in dump_json(failure.model_dump()).encode()
    envelope = await render_stub_request(
        {"url": "http://127.0.0.1:1/x", "options": {"respect_robots": False}},
        policy_file_sha256=expected,
    )
    assert marker in _starlette_json(await arender_response_from_result(envelope))
    assert SHA_A != expected
