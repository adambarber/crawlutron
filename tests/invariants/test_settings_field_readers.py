"""Every declared CrawlerSettings field is read by a production consumer.

A field with no reader is accepted, documented, then silently dropped, so the
read set is measured on the settings INSTANCE, never by grepping for a name.
"""

from __future__ import annotations

import ast
import re
import sys
from collections.abc import Iterable
from dataclasses import fields
from pathlib import Path

from crawlutron.config.settings import CrawlerSettings

#: Frames that touch a field only as a side effect of copying or printing the value:
#: a repr or an equality check reads every field and would green the whole gate.
_NOT_A_READER = frozenset(
    {
        "__repr__",
        "__eq__",
        "__ne__",
        "__hash__",
        "__reduce__",
        "__reduce_ex__",
        "__copy__",
        "__deepcopy__",
        "replace",
        "asdict",
        "astuple",
        "_asdict_inner",
    }
)


class _RecordingSettings(CrawlerSettings):
    """A settings value that records every declared field name and the reading file."""

    def __init__(self, source: CrawlerSettings, touched: set[tuple[str, str]]) -> None:
        for item in fields(CrawlerSettings):
            object.__setattr__(self, item.name, getattr(source, item.name))
        object.__setattr__(self, "_touched", touched)

    def __getattribute__(self, name: str):
        frame = sys._getframe(1)
        if not name.startswith("_") and frame.f_code.co_name not in _NOT_A_READER:
            object.__getattribute__(self, "_touched").add((name, frame.f_code.co_filename))
        return object.__getattribute__(self, name)


def _production_reads(touched: set[tuple[str, str]]) -> dict[str, set[str]]:
    """Field name -> the production files that read it, excluding test frames.

    A test that calls a production function is a real read; a test that touches
    the attribute itself is not, and the file is how the two are told apart.
    """
    return {
        name: sources
        for name, sources in (
            (
                touched_name,
                {
                    where
                    for where_name, where in touched
                    if where_name == touched_name and not _in_tests(where)
                },
            )
            for touched_name in {touched_name for touched_name, _ in touched}
        )
        if sources
    }


def _in_tests(where: str) -> bool:
    """Whether a reading frame lives under the test tree rather than in production."""
    return "/tests/" in Path(where).as_posix()


def _armed_env(tmp_path, base_url: str) -> dict[str, str]:
    """Settings whose values arm the branches a plain default would short-circuit."""
    return {
        "CRAWLUTRON_CACHE_DIR": str(tmp_path),
        "CRAWLUTRON_LOG_FILE": str(tmp_path / "service.log"),
        "CRAWLUTRON_COOKIE_PERSISTENCE_ENABLED": "true",
        "CRAWLUTRON_COOKIE_ENCRYPTION_KEY": "settingsfix-cookie-key",
        "CRAWLUTRON_CONTENT_CACHE_ENABLED": "true",
        "CRAWLUTRON_WARMUP_URLS": f"{base_url}/warmup",
        "CRAWLUTRON_USER_AGENT": "settingsfix-agent",
        "CRAWLUTRON_HEADLESS": "false",
        "CRAWLUTRON_KEY_ADMIN_TOKEN": "settingsfix-admin",
        "CRAWLUTRON_SEARCH_PROVIDER": "auto",
        "CRAWLUTRON_TAVILY_API_KEY": "tavily-key",
        "CRAWLUTRON_BRAVE_API_KEY": "brave-key",
        "CRAWLUTRON_SERPER_API_KEY": "serper-key",
        "CRAWLUTRON_WEBHOOK_SECRET": "hook-secret",
        "CRAWLUTRON_GLOBAL_CONCURRENCY": "4",
    }


async def _drive_app(recorder: CrawlerSettings, env: dict[str, str], monkeypatch, base_url: str) -> None:
    """Boot the real app on the held settings and speak to its HTTP doors."""
    from crawlutron_rest.main import create_app
    from tests._async_harnesses import serve
    from tests._lifespan_doubles import stub_heavy_teardown

    # Production reads these through the settings cache; the same values go into the
    # environment so a door that reaches the cache sees the armed configuration.
    for key, value in env.items():
        monkeypatch.setenv(key, value)
    _stand_in_settings_home(recorder, monkeypatch)
    stub_heavy_teardown(monkeypatch)
    app = create_app(settings=recorder)
    async with app.router.lifespan_context(app):
        async with serve(app) as client:
            assert (await client.get("/health")).status_code == 200
            assert (await client.get("/v1/capabilities")).status_code == 200
            admin = await client.get("/v1/keys", headers={"X-API-Key": recorder.key_admin_token})
            assert admin.status_code == 200
            crawled = await client.post("/v1/crawl", json={"url": f"{base_url}/"})
            assert crawled.status_code == 200, crawled.text
        await _register_watch(app, recorder, base_url)
    await _drive_renderer(recorder)
    _drive_render_options(recorder, base_url)
    await _drive_extraction(recorder, base_url)
    await _drive_search(recorder, monkeypatch)
    _drive_webhooks()
    await _drive_transport_doors(recorder)
    await _drive_render_document(recorder, monkeypatch)


async def _drive_render_document(recorder: CrawlerSettings, monkeypatch) -> None:
    """A render's document extraction reads the held knobs at its own door.

    The fetch is refused at DNS -- the egress proxy owns resolution -- so only
    admission runs, and admission is where the deadline and ceiling are read.
    """
    from crawlutron.transport import browser
    from tests._extract_admission_harness import refuse_app_dns
    from tests._policy_factories import canonical

    refuse_app_dns(monkeypatch)
    renderer = browser.BrowserRenderer(settings=recorder)
    try:
        report = canonical("http://documents.example/report.pdf")
        assert await renderer.pdf_text_extractor(report, 1.0) == ""
        assert await renderer.pdf_text_extractor(report) == ""
    finally:
        await renderer.close()


def _stand_in_settings_home(recorder: CrawlerSettings, monkeypatch) -> None:
    """The process-cache door: each site's own binding stands in for that home.

    Patched before the app boots, because the app's own cache build is one of the
    reads being measured.
    """
    from crawlutron.service import webhooks
    from crawlutron.transport import content_cache

    monkeypatch.setattr(webhooks, "get_cached_settings", lambda: recorder)
    monkeypatch.setattr(content_cache, "get_cached_settings", lambda: recorder)


async def _drive_transport_doors(recorder: CrawlerSettings) -> None:
    """The shared cache TTL and the three connection-pool limits, at their doors."""
    from crawlutron.transport import content_cache, pooled_clients

    content_cache.shared_content_cache()
    pooled_clients.get_async_http_client(recorder)


async def _register_watch(app, recorder: CrawlerSettings, base_url: str) -> None:
    """One watch registration through the shared core the REST and MCP doors run."""
    from crawlutron.models.caller_identity import CallerIdentity
    from crawlutron.models.watch_create_request import WatchCreateRequest
    from crawlutron.service.watch_cores import register_watch_core

    await register_watch_core(
        WatchCreateRequest(url=f"{base_url}/watched", interval_seconds=60),
        app.state.watch_store,
        recorder,
        CallerIdentity(caller_id="gate-caller", authenticated=True),
        interval_floor=0.0,
    )


async def _drive_renderer(recorder: CrawlerSettings) -> None:
    """Build the real renderer on the held settings and ask for its launch kwargs."""
    from crawlutron.transport.browser import BrowserRenderer

    renderer = BrowserRenderer(settings=recorder)
    try:
        assert renderer.driver.browser_kwargs({})["headless"] is False
    finally:
        await renderer.close()


def _drive_render_options(recorder: CrawlerSettings, base_url: str) -> None:
    """The /v1/render option funnel merges the request over the settings defaults."""
    from crawlutron.models.render_request import RenderRequest
    from crawlutron.service.render import render_options_for

    render_options_for(RenderRequest(url=f"{base_url}/"), recorder)


async def _drive_extraction(recorder: CrawlerSettings, base_url: str) -> None:
    """One document extraction carries the deadline and the admission ceiling; one
    markup extraction carries the extraction caps."""
    from crawlutron.transport.content_pipeline import run_extraction

    await run_extraction(
        content=b"%PDF-1.4\n% settings gate\n",
        decoded="",
        content_type="application/pdf",
        final_url=None,
        default_method="http_body",
        markdown=False,
        settings=recorder,
    )
    await run_extraction(
        content=f'<html><body><a href="{base_url}/">x</a></body></html>',
        decoded="x",
        content_type="text/html",
        final_url=None,
        default_method="http_html",
        markdown=True,
        settings=recorder,
    )


async def _drive_search(recorder: CrawlerSettings, monkeypatch) -> None:
    """One search call: the provider resolution reads the keys, the handler reads
    its limits and timeout; the provider's network is the only substituted part."""
    from crawlutron.models.search_request import SearchRequest
    from crawlutron.search import endpoint as endpoint_module
    from crawlutron.search.providers_api import get_search_provider

    provider = get_search_provider(recorder)

    async def _no_results(_query: str, _limit: int, _timeout: float) -> list[object]:
        return []

    monkeypatch.setattr(provider, "search", _no_results)
    monkeypatch.setattr(endpoint_module, "get_search_provider", lambda _settings: provider)
    await endpoint_module.search(SearchRequest(query="settings gate"), settings=recorder)


def _drive_webhooks() -> None:
    """The two settings-backed webhook knobs, read at their own doors."""
    from crawlutron.service import webhooks

    webhooks.max_webhook_size()
    webhooks.webhook_secret()


#: The render path's document extraction is a second consumer of these two; it
#: must take them from the render's held settings, never the settings home.
_RENDER_DOCUMENT_KNOBS = ("extraction_doc_timeout", "extraction_doc_acquire_timeout")


async def test_every_declared_setting_is_read_by_a_production_consumer(
    monkeypatch, tmp_path, base_url
) -> None:
    touched: set[tuple[str, str]] = set()
    env = _armed_env(tmp_path, base_url)
    recorder = _RecordingSettings(CrawlerSettings.from_mapping(env), touched)
    await _drive_app(recorder, env, monkeypatch, base_url)
    reads = _production_reads(touched)
    declared = {item.name for item in fields(CrawlerSettings)}
    assert declared, "the dataclass declares no fields: the scan read an empty roster"
    assert reads, "the workload never read a settings field: the recorder is not installed"
    unread = declared - set(reads)
    assert not unread, "declared settings no production reader touched:\n  " + "\n  ".join(
        _unread_verdicts(unread)
    )
    unattributed = [
        name
        for name in _RENDER_DOCUMENT_KNOBS
        if not any(source.endswith("transport/document.py") for source in reads.get(name, ()))
    ]
    assert not unattributed, (
        "the render document door took these knobs from somewhere else than the held settings:\n  "
        + "\n  ".join(
            f"{name}: read from {sorted(reads.get(name, ()))} -- transport/document.py never read it"
            for name in unattributed
        )
    )


def test_the_document_budget_prefers_the_explicit_budget_and_the_held_ceiling() -> None:
    """An explicit request budget is the deadline; the held ceiling always binds."""
    from crawlutron.transport.document import document_budget

    held = CrawlerSettings.from_mapping(
        {"CRAWLUTRON_EXTRACTION_DOC_TIMEOUT": "10.0", "CRAWLUTRON_EXTRACTION_DOC_ACQUIRE_TIMEOUT": "8.0"}
    )
    assert document_budget(None, held) == (10.0, 8.0)
    assert document_budget(0.5, held) == (0.5, 8.0)
    assert document_budget(None, None) == (None, None)
    assert document_budget(0.5, None) == (0.5, None)


async def test_the_renderer_forwards_its_held_settings_to_the_document_door(monkeypatch) -> None:
    """A render's held settings reach its document extraction; none means the home."""
    from crawlutron.transport import browser
    from tests._policy_factories import canonical

    seen: list[CrawlerSettings | None] = []

    async def _spy(_url, _timeout=None, *, settings=None) -> str:
        seen.append(settings)
        return "text"

    monkeypatch.setattr(browser, "extract_document_text", _spy)
    held = CrawlerSettings.from_mapping({"CRAWLUTRON_EXTRACTION_DOC_ACQUIRE_TIMEOUT": "1.5"})
    renderer = browser.BrowserRenderer(settings=held)
    try:
        assert await renderer.pdf_text_extractor(canonical("http://x/d.pdf"), 1.0) == "text"
        assert seen == [held], f"the renderer held settings but the door received {seen[-1]!r}"
        holding = browser.BrowserRenderer()
        try:
            await holding.pdf_text_extractor(canonical("http://x/d.pdf"))
        finally:
            await holding.close()
    finally:
        await renderer.close()
    assert seen == [held, None], "a renderer with no settings must defer to the settings home"


def _production_mentions() -> dict[str, list[tuple[str, int, str]]]:
    """Every ``.<field>`` / ``getattr`` site outside settings.py, for failure messages.

    A census cannot tell a settings read from a same-named attribute on another
    object, which is why the gate itself is the runtime recorder.
    """
    from tests._walk_trees import app_trees
    from tests.chokepoint_paths import REPO_ROOT

    declared = {item.name for item in fields(CrawlerSettings)}
    settings_module = REPO_ROOT / "packages/core/src/crawlutron/config/settings.py"
    mentions: dict[str, list[tuple[str, int, str]]] = {}
    for path, tree in app_trees():
        if path == settings_module:
            continue
        relative = path.relative_to(REPO_ROOT).as_posix()
        for node in ast.walk(tree):
            if isinstance(node, ast.Attribute) and node.attr in declared:
                mentions.setdefault(node.attr, []).append((relative, node.lineno, ast.unparse(node.value)))
            elif (
                isinstance(node, ast.Call)
                and getattr(node.func, "id", "") == "getattr"
                and len(node.args) >= 2
                and isinstance(node.args[1], ast.Constant)
                and node.args[1].value in declared
            ):
                mentions.setdefault(node.args[1].value, []).append(
                    (relative, node.lineno, ast.unparse(node.args[0]))
                )
    return mentions


#: A receiver spelling that could plausibly hold the settings value: the census
#: cannot type the receiver, so this only labels the failure message.
_SETTINGS_SHAPED = re.compile(r"settings|cls", re.IGNORECASE)


def _unread_verdicts(unread: Iterable[str]) -> list[str]:
    """Name each unread field with the situation its production mentions imply."""
    mentions = _production_mentions()
    verdicts: list[str] = []
    for name in sorted(unread):
        sites = mentions.get(name, [])
        where = ", ".join(f"{path}:{line} ({receiver})" for path, line, receiver in sites[:5])
        if not sites:
            verdicts.append(
                f"{name}: declared and named by no production source -- a new field must ship its consumer"
            )
        elif any(_SETTINGS_SHAPED.search(receiver) for _, _, receiver in sites):
            verdicts.append(f"{name}: a settings-shaped reader exists but never ran (reader drift?): {where}")
        else:
            verdicts.append(f"{name}: only same-named attributes on other objects (name collision?): {where}")
    return verdicts


def test_a_touch_from_a_test_frame_is_not_a_production_read() -> None:
    """A field touched by a test helper itself must not green the gate."""
    touched: set[tuple[str, str]] = set()
    recorder = _RecordingSettings(CrawlerSettings.from_mapping({}), touched)
    assert recorder.cache_dir
    assert touched, "the recorder did not record the touch"
    assert _production_reads(touched) == {}, f"a test frame was credited as production: {touched}"


def test_a_copied_or_printed_value_is_not_a_read() -> None:
    """repr/eq/asdict touch every field; counting them would green the whole gate."""
    import dataclasses

    touched: set[tuple[str, str]] = set()
    recorder = _RecordingSettings(CrawlerSettings.from_mapping({}), touched)
    twin = _RecordingSettings(CrawlerSettings.from_mapping({}), set())
    repr(recorder)
    assert recorder == twin
    dataclasses.asdict(recorder)
    assert not touched, f"copy shapes counted as reads: {sorted(touched)}"
    assert recorder.cache_dir  # the same instance still records a real read
    assert [name for name, _where in touched] == ["cache_dir"]
