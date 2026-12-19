"""Registration is the only edge that decides anything -- it admits the URL
through deployment policy and persists canonical identity. Everything status
reports was written by the sweep, so tests write via the store, read via the API.
"""

import pytest
from httpx import Response

from crawlutron.models.webhook_target import WebhookTarget
from crawlutron.vocabulary.taxonomy import CrawlClassification
from safe_url.host_policy import HostPolicy
from tests._assertions import block_private_targets
from tests._nested_secret_fixtures import (
    MALFORMED_QUIET_QUERIES,
    MALFORMED_SECRET_QUERIES,
    NESTED_SECRET_REFUSALS,
    PERCENT_INSERTION_QUERIES,
    PUNCTUATION_PREFIXES,
    QUIET_CANONICAL_QUERY,
    QUIET_PUNCTUATION_CANONICAL,
    QUIET_QUERIES,
    SECRET_NAMES,
    expected_punctuation_secret,
    expected_secret_name,
    invalid_utf8_insertion_queries,
    matrix_chunks,
    punctuation_leak_queries,
)
from tests._policy_factories import canonical
from tests._watch_harnesses import keyed_watches_client, watch_client

TARGET = "http://example.com/feed.xml"
INTERVAL = 900
WEBHOOK = "https://127.0.0.1:9/hook"
#: A delivery URL whose credential is the PATH itself (#1815): no vendor list sees it.
PATH_SECRET_WEBHOOK = "https://api.telegram.org/bot123456:AAHsecretTOKEN/sendMessage"


async def _register(watch_store, *, keyed: bool = False, **payload) -> Response:
    """One registration POST against the watch door, answered by the response."""
    client_cm = keyed_watches_client(watch_store) if keyed else watch_client(watch_store)
    async with client_cm as client:
        return await client.post("/v1/watches", json=payload)


async def _post_query(watch_store, query: str) -> tuple[str, Response]:
    """Register one watch whose feed URL carries ``query``, returning the URL and response."""
    url = f"https://watcher.example.com/feed?{query}"
    return url, await _register(watch_store, url=url, interval_seconds=INTERVAL)


async def _assert_refused_query(watch_store, query: str, expected_secret: str) -> Response:
    """Assert one watch query is refused with the exact body and no persisted watch."""
    _url, response = await _post_query(watch_store, query)
    assert response.status_code == 422, response.text
    assert response.json() == _watch_refusal_body(expected_secret)
    assert await watch_store.alist_watches() == []
    return response


def _watch_refusal_body(secret: str) -> dict[str, object]:
    """Exact wire refusal body for a credential-shaped watch query parameter."""
    return {
        "code": "validation_error",
        "message": "Request validation failed",
        "details": {
            "errors": [
                {
                    "msg": f"watch URL query parameter {secret!r} carries credential-shaped "
                    "vocabulary and is refused"
                }
            ]
        },
    }


async def _assert_quiet_query_admitted(watch_store, query: str) -> str:
    """Register a quiet query and return its admitted URL, asserting it never masks data."""
    _url, response = await _post_query(watch_store, query)
    assert response.status_code == 201, response.text
    url = response.json()["url"]
    assert isinstance(url, str) and "[REDACTED]" not in url
    return url


async def test_registration_admits_the_url_and_schedules_the_first_check(watch_store):
    response = await _register(
        watch_store, keyed=True, url=TARGET, interval_seconds=INTERVAL, webhook_url=WEBHOOK
    )

    assert response.status_code == 201, response.text
    body = response.json()
    assert body["url"] == TARGET
    assert body["interval_seconds"] == INTERVAL
    assert body["webhook_url"] == "https://127.0.0.1:9/[REDACTED]"
    assert body["status"] == "active"
    assert body["last_outcome"] is None
    assert body["validators"] == {"etag": None, "last_modified": None}
    # One registration stamps both, so the first check is exactly one interval out -- not one interval plus
    # however long the handler took to answer.
    assert body["next_check_at"] == pytest.approx(body["created_at"] + INTERVAL)


async def test_a_poll_only_watch_registers_with_no_webhook(watch_store):
    response = await _register(watch_store, url=TARGET, interval_seconds=INTERVAL)

    assert response.status_code == 201, response.text
    assert response.json()["webhook_url"] is None


async def test_an_anonymous_caller_cannot_register_a_webhook_watch(watch_store):
    """#1151: a webhook target turns the watch into a relay; the relay needs identity."""
    response = await _register(watch_store, url=TARGET, interval_seconds=INTERVAL, webhook_url=WEBHOOK)

    assert response.status_code == 401, response.text
    body = response.json()
    assert body["code"] == "invalid_api_key"
    assert "API key" in body["message"]
    assert "watch limit" not in body["message"].lower()
    assert await watch_store.alist_watches() == []


async def test_the_webhook_refusal_is_authentication_not_the_anonymous_cap(watch_store, monkeypatch):
    """With the shared anonymous bucket full a webhook registration still answers the
    auth refusal, while a poll-only one answers the cap: the reasons stay separable."""
    monkeypatch.setattr("crawlutron.service.watch_cores.MAX_WATCHES_PER_CALLER", 1)
    async with watch_client(watch_store) as client:
        first = await client.post("/v1/watches", json={"url": TARGET, "interval_seconds": INTERVAL})
        webhook = await client.post(
            "/v1/watches",
            json={"url": "http://example.com/hook", "interval_seconds": INTERVAL, "webhook_url": WEBHOOK},
        )
        poll_only = await client.post(
            "/v1/watches", json={"url": "http://example.com/poll", "interval_seconds": INTERVAL}
        )

    assert first.status_code == 201, first.text
    assert webhook.status_code == 401, webhook.text
    assert webhook.json()["code"] == "invalid_api_key"
    assert poll_only.status_code == 429, poll_only.text
    assert poll_only.json()["code"] == "watch_limit_exceeded"


async def test_an_anonymous_webhook_registration_spends_no_admission_work(watch_store, monkeypatch):
    """#1151: the door refuses the relay caller BEFORE webhook admission runs, so a
    refused anonymous request never validates an attacker-chosen target."""
    from crawlutron_rest.api import watch_router

    admitted: list[str] = []
    real_admit = watch_router.admit_webhook_target

    async def _spy(url, *, host_policy):
        admitted.append(url)
        return await real_admit(url, host_policy=host_policy)

    monkeypatch.setattr(watch_router, "admit_webhook_target", _spy)

    response = await _register(watch_store, url=TARGET, interval_seconds=INTERVAL, webhook_url=WEBHOOK)

    assert response.status_code == 401, response.text
    assert response.json()["code"] == "invalid_api_key"
    assert admitted == [], f"admission ran for a refused caller: {admitted}"
    assert await watch_store.alist_watches() == []


async def test_an_empty_webhook_url_is_refused_not_silently_polled(watch_store):
    """The boundary of "carries a webhook target": a present-but-empty string is not
    a target, and admission refuses it instead of registering a silent poll-only watch."""
    response = await _register(watch_store, url=TARGET, interval_seconds=INTERVAL, webhook_url="")

    assert response.status_code == 422, response.text
    assert response.json()["code"] == "validation_error"
    assert await watch_store.alist_watches() == []


async def test_a_stored_path_secret_is_masked_on_every_read_door(watch_store):
    """Both read doors return the row, so the projection is the only thing on the wire (#1815)."""
    registered = watch_store.create(
        canonical(TARGET),
        interval_seconds=INTERVAL,
        now=0.0,
        webhook_url=WebhookTarget.admit(PATH_SECRET_WEBHOOK, host_policy=HostPolicy.unrestricted()),
    )

    async with watch_client(watch_store) as client:
        one = await client.get(f"/v1/watches/{registered.watch_id}")
    async with keyed_watches_client(watch_store) as client:
        listed = await client.get("/v1/watches")

    assert one.status_code == 200, one.text
    assert "AAHsecretTOKEN" not in one.text, one.text
    assert one.json()["webhook_url"] == "https://api.telegram.org/[REDACTED]"
    assert listed.status_code == 200, listed.text
    assert "AAHsecretTOKEN" not in listed.text, listed.text
    # The row still delivers: only the projections are masked.
    assert registered.delivery_url() == PATH_SECRET_WEBHOOK


async def test_a_url_this_deployment_will_not_crawl_is_refused(watch_store, monkeypatch):
    block_private_targets(monkeypatch)

    response = await _register(watch_store, url="http://127.0.0.1:9/", interval_seconds=INTERVAL)

    assert response.status_code == 422, response.text
    assert await watch_store.alist_watches() == []


async def test_a_webhook_this_deployment_cannot_deliver_to_is_refused(watch_store, monkeypatch):
    """Refused at registration, not on the first change: the caller can fix it now."""
    block_private_targets(monkeypatch)

    response = await _register(
        watch_store, keyed=True, url=TARGET, interval_seconds=INTERVAL, webhook_url=WEBHOOK
    )

    assert response.status_code == 422, response.text
    assert await watch_store.alist_watches() == []


async def test_an_http_webhook_is_refused(watch_store):
    """A non-https callback target would deliver the change notification
    TLS-less; registration requires https:// (#651)."""
    response = await _register(
        watch_store,
        keyed=True,
        url=TARGET,
        interval_seconds=INTERVAL,
        webhook_url="http://receiver.example/hook",
    )
    assert response.status_code == 422, response.text
    assert await watch_store.alist_watches() == []


async def test_a_webhook_with_a_secret_query_param_is_refused(watch_store):
    """A secret-named query param would persist plaintext at rest in
    watches.webhook_url; admission refuses it (webhook auth is policy
    credentials, never URL params)."""
    response = await _register(
        watch_store,
        keyed=True,
        url=TARGET,
        interval_seconds=INTERVAL,
        webhook_url="https://receiver.example/hook?token=secret123",
    )
    assert response.status_code == 422, response.text
    assert "secret123" not in response.text
    assert await watch_store.alist_watches() == []


async def test_a_non_positive_interval_is_refused(watch_store):
    response = await _register(watch_store, url=TARGET, interval_seconds=0)

    assert response.status_code == 422, response.text


async def test_listing_returns_every_registered_watch(watch_store):
    async with keyed_watches_client(watch_store) as client:
        first = await client.post("/v1/watches", json={"url": TARGET, "interval_seconds": INTERVAL})
        await client.post(
            "/v1/watches",
            json={"url": "http://example.com/other", "interval_seconds": 60},
        )

        listing = await client.get("/v1/watches")

    assert listing.status_code == 200, listing.text
    watches = listing.json()["watches"]
    assert len(watches) == 2
    # Registration order, oldest first.
    assert watches[0]["watch_id"] == first.json()["watch_id"]
    assert {watch["url"] for watch in watches} == {TARGET, "http://example.com/other"}


async def test_status_reports_what_the_sweep_recorded(watch_store):
    """The status endpoints read the row the sweep writes, not their own bookkeeping."""
    registered = watch_store.create(canonical(TARGET), interval_seconds=INTERVAL, now=1_000.0)
    # A prior successful fetch established the etag; the revalidation below kept it.
    watch_store.claim_due(2_000.0, "sweeper-a", claim_seconds=300.0)
    watch_store.record_check(
        registered.watch_id,
        outcome=CrawlClassification.rendered,
        now=1_500.0,
        next_check_at=2_000.0,
        etag='"v1"',
        claimed_by="sweeper-a",
    )
    watch_store.claim_due(3_000.0, "sweeper-a", claim_seconds=300.0)
    watch_store.record_check(
        registered.watch_id,
        outcome=CrawlClassification.not_modified,
        now=2_000.0,
        next_check_at=3_000.0,
        claimed_by="sweeper-a",
    )

    async with watch_client(watch_store) as client:
        response = await client.get(f"/v1/watches/{registered.watch_id}")

    assert response.status_code == 200, response.text
    body = response.json()
    assert body["last_outcome"] == "not_modified"
    assert body["last_checked_at"] == 2_000.0
    assert body["next_check_at"] == 3_000.0
    assert body["validators"]["etag"] == '"v1"'


async def test_an_unknown_watch_is_not_found(watch_store):
    async with watch_client(watch_store) as client:
        read = await client.get("/v1/watches/nope")
        removed = await client.delete("/v1/watches/nope")

    assert read.status_code == 404, read.text
    assert read.json()["code"] == "not_found"
    assert removed.status_code == 404, removed.text


async def test_deleting_a_watch_stops_it_being_checked(watch_store):
    registered = watch_store.create(
        canonical(TARGET),
        interval_seconds=INTERVAL,
        now=0.0,
        webhook_url=WebhookTarget.admit(WEBHOOK, host_policy=HostPolicy.unrestricted()),
    )

    async with watch_client(watch_store) as client:
        removed = await client.delete(f"/v1/watches/{registered.watch_id}")
        read = await client.get(f"/v1/watches/{registered.watch_id}")

    assert removed.status_code == 204, removed.text
    assert read.status_code == 404, read.text
    # The row is gone, so a sweep cannot find a watch nobody is watching.
    assert await watch_store.adue(10_000.0) == []


async def test_a_watch_url_with_a_credential_shaped_query_param_is_refused(watch_store):
    """#660: watch URLs carrying credential-shaped query parameters are refused
    at creation, naming the parameter."""
    await _assert_refused_query(watch_store, "token=x", "token")


@pytest.mark.parametrize(("query", "expected_secret"), NESTED_SECRET_REFUSALS)
async def test_a_watch_url_with_a_name_embedded_secret_pair_is_refused(watch_store, query, expected_secret):
    """Kills mutant: one-decode watch admission admitting a nested encoded secret name."""
    await _assert_refused_query(watch_store, query, expected_secret)


@pytest.mark.parametrize(
    "tail",
    [
        "?tail=SECVAL7",
        ";tail=SECVAL7",
        "&quot;&gt;SECVAL7&lt;/a&gt;",
        "&#34;SECVAL7",
        "&#x22;SECVAL7",
        "&gt;SECVAL7",
        "&amp;SECVAL7",
    ],
)
async def test_a_watch_url_with_a_subdelimiter_or_entity_secret_value_tail_is_refused(watch_store, tail):
    """Kills mutants: watch admission dropping a secret whose value continues past ?/;/entity (#2386)."""
    await _assert_refused_query(watch_store, f"token=SECVAL7{tail}", "token")


@pytest.mark.parametrize("query", ["q=a=b", "q=x=y", "x%2Fmode%3Dgrid=1", "x%3Amode%3Dgrid=1"])
async def test_a_watch_url_with_ordinary_nested_or_prefixed_names_is_admitted(watch_store, query):
    """Quiet row: ordinary nested values and slash/colon prefixes are admitted."""
    await _assert_quiet_query_admitted(watch_store, query)


@pytest.mark.parametrize("prefix", PUNCTUATION_PREFIXES)
async def test_a_watch_url_with_a_punctuation_prefixed_secret_name_is_refused(watch_store, prefix):
    """Kills mutant: watch admission missing punctuation-prefixed token/key/pass names (#2386)."""
    async with watch_client(watch_store) as client:
        for name in SECRET_NAMES:
            for query in punctuation_leak_queries(prefix, name):
                url = f"https://watcher.example.com/feed?{query}"
                response = await client.post("/v1/watches", json={"url": url, "interval_seconds": INTERVAL})
                if prefix == "#":
                    assert response.status_code == 201, response.text
                    expected_query = "x=" if query.startswith("x") else "q=a"
                    assert response.json()["url"] == (f"https://watcher.example.com/feed?{expected_query}")
                    continue
                assert response.status_code == 422, response.text
                expected_secret = expected_punctuation_secret(prefix, name, query)
                assert response.json() == _watch_refusal_body(expected_secret)
    if prefix != "#":
        assert await watch_store.alist_watches() == []


@pytest.mark.parametrize("query", QUIET_QUERIES)
async def test_a_watch_url_with_quiet_punctuation_prefix_is_admitted(watch_store, query):
    """Quiet rows: benign slash/colon/matrix prefixes are admitted unredacted."""
    url = await _assert_quiet_query_admitted(watch_store, query)
    assert url == f"https://watcher.example.com/feed?{QUIET_PUNCTUATION_CANONICAL[query]}"


@pytest.mark.parametrize(
    ("query", "expected_secret"),
    [
        ("token;=SECVAL7", "token;"),
        ("a=1&token;=SECVAL7", "token;"),
        ("a=1&key;=SECVAL7", "key;"),
        ("a=1&pass;=SECVAL7", "pass;"),
        ("token%3B=SECVAL7", "token;"),
        ("a=1&token%3B=SECVAL7", "token;"),
        ("a=1&amp;token=x", "amp;token"),
        ("a=1&amp;token&b=2", "amp;token"),
        ("a=1&amp;token&=x", "amp;token"),
        ("a=1&amp;amp;token", "amp;amp;token"),
    ],
)
async def test_a_watch_url_with_a_semicolon_named_secret_is_refused(watch_store, query, expected_secret):
    """Kills mutants: semicolon or entity-collision secret hidden by pair grammar (#2386)."""
    await _assert_refused_query(watch_store, query, expected_secret)


@pytest.mark.parametrize("query", MALFORMED_SECRET_QUERIES)
async def test_a_watch_url_with_malformed_percent_secret_name_is_refused(watch_store, query):
    """Kills mutant: NormalizedUrl replacement corrupting the raw refusal check (#2386)."""
    await _assert_refused_query(watch_store, query, expected_secret_name(query))
    fragment = await _register(
        watch_store,
        url=f"https://watcher.example.com/feed#x%{query.split('%', 1)[1].split('=', 1)[0]}=SECVAL7",
        interval_seconds=INTERVAL,
    )
    assert fragment.status_code == 201, fragment.text
    assert fragment.json()["url"] == "https://watcher.example.com/feed"


@pytest.mark.parametrize("query", MALFORMED_QUIET_QUERIES)
async def test_a_watch_url_with_quiet_malformed_percent_query_is_byte_identical(watch_store, query):
    """Quiet rows: benign malformed-percent queries stay byte-identical on admission."""
    _url, response = await _post_query(watch_store, query)
    assert response.status_code == 201, response.text
    assert response.json()["url"] == f"https://watcher.example.com/feed?{QUIET_CANONICAL_QUERY[query]}"


async def _assert_watch_queries_refused(watch_store, queries, monkeypatch) -> None:
    """Assert every query is refused with the exact body, all in one client session."""
    monkeypatch.setenv("CRAWLUTRON_TRUSTED_PROXY_HOPS", "1")
    async with watch_client(watch_store) as client:
        for index, query in enumerate(queries):
            raw_name = query.rsplit("=", 1)[0]
            response = await client.post(
                "/v1/watches",
                json={"url": f"https://watcher.example.com/feed?{query}", "interval_seconds": INTERVAL},
                headers={"x-forwarded-for": f"198.51.100.{201 + index % 20}"},
            )
            assert response.json() == _watch_refusal_body(raw_name)
    assert await watch_store.alist_watches() == []


def _query_chunks(queries: tuple[str, ...]) -> tuple[tuple[str, ...], ...]:
    """Split one matrix into per-test chunks so no single test exceeds a few seconds."""
    return matrix_chunks(queries, size=120)


@pytest.mark.parametrize("queries", _query_chunks(PERCENT_INSERTION_QUERIES))
async def test_a_watch_url_with_percent_insertion_secret_names_is_refused(watch_store, monkeypatch, queries):
    """Kills mutant: whole-escape drop hiding every roster name with a % insertion (#2386)."""
    await _assert_watch_queries_refused(watch_store, queries, monkeypatch)


@pytest.mark.parametrize("queries", _query_chunks(invalid_utf8_insertion_queries()))
async def test_a_watch_url_with_invalid_utf8_escape_insertions_is_refused(watch_store, monkeypatch, queries):
    """Kills mutant: watch raw refusal missing invalid escapes inserted mid-name or leading."""
    await _assert_watch_queries_refused(watch_store, queries, monkeypatch)


async def test_a_mistyped_field_is_refused_rather_than_dropped(watch_store):
    """#723: a typo'd key was silently discarded, registering a watch that never notifies."""
    response = await _register(
        watch_store,
        url=TARGET,
        interval_seconds=INTERVAL,
        webhok_url=WEBHOOK,
    )

    assert response.status_code == 422, response.text
    assert "webhok_url" in response.text, response.text
    assert await watch_store.alist_watches() == []
