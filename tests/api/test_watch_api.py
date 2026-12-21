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
from tests._policy_factories import canonical
from tests._watch_harnesses import keyed_watches_client, watch_client

TARGET = "http://example.com/feed.xml"
INTERVAL = 900
WEBHOOK = "https://127.0.0.1:9/hook"
#: A delivery URL whose credential is the PATH itself (#1815): no vendor list sees it.
PATH_SECRET_WEBHOOK = "https://api.telegram.org/bot123456:AAHsecretTOKEN/sendMessage"


def _assert_watch_refused(response: Response, expected: str) -> None:
    assert response.status_code == 422, response.text
    assert response.json()["details"]["errors"][0]["msg"] == expected


def _assert_validation_rejected(response: Response) -> None:
    assert response.status_code == 422, response.text
    assert response.json()["code"] == "validation_error"


async def _register(watch_store, *, keyed: bool = False, **payload) -> Response:
    """One registration POST against the watch door, answered by the response."""
    client_cm = keyed_watches_client(watch_store) if keyed else watch_client(watch_store)
    async with client_cm as client:
        return await client.post("/v1/watches", json=payload)


async def _anonymous_webhook_register(watch_store) -> Response:
    response = await _register(watch_store, url=TARGET, interval_seconds=INTERVAL, webhook_url=WEBHOOK)
    assert response.status_code == 401, response.text
    body = response.json()
    assert body["code"] == "invalid_api_key"
    assert await watch_store.alist_watches() == []
    return response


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


async def test_nested_percent_depth_is_refused_at_every_depth(watch_store):
    """Kills mutant: watch admission decoding nested percent pairs only to depth 4."""
    for depth in range(1, 13):
        value = "%3Ftoken%3DSECRETVAL"
        for _ in range(depth - 1):
            value = value.replace("%", "%25")
        response = await _register(
            watch_store, url=f"https://watcher.example.com/feed?next={value}", interval_seconds=INTERVAL
        )
        _assert_watch_refused(
            response,
            "watch URL query parameter '[REDACTED]' carries credential-shaped vocabulary and is refused",
        )
    assert await watch_store.alist_watches() == []


@pytest.mark.parametrize(
    "host", ["auth.example.com", "token.example.com", "codecov.io", "code.example.com", "monkey.example.com"]
)
async def test_quiet_host_labels_are_admitted_without_rewriting(watch_store, host):
    """Kills mutant: watch admission over-refusing plain DNS labels with secret-like names."""
    url = f"https://{host}/feed?q=hello"
    response = await _register(watch_store, url=url, interval_seconds=INTERVAL)
    assert response.status_code == 201, response.text
    assert response.json()["url"] == url


async def test_a_malformed_watch_url_is_refused_by_validation(watch_store):
    """Kills mutant: malformed bracket URL escaping the admission guard as a crash."""
    response = await _register(watch_store, url="https://[::1", interval_seconds=INTERVAL)
    _assert_validation_rejected(response)
    assert await watch_store.alist_watches() == []


async def test_a_poll_only_watch_registers_with_no_webhook(watch_store):
    response = await _register(watch_store, url=TARGET, interval_seconds=INTERVAL)

    assert response.status_code == 201, response.text
    assert response.json()["webhook_url"] is None


async def test_an_anonymous_caller_cannot_register_a_webhook_watch(watch_store):
    """#1151: a webhook target turns the watch into a relay; the relay needs identity."""
    response = await _anonymous_webhook_register(watch_store)

    body = response.json()
    assert "API key" in body["message"]
    assert "watch limit" not in body["message"].lower()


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

    await _anonymous_webhook_register(watch_store)
    assert admitted == [], f"admission ran for a refused caller: {admitted}"


async def test_an_empty_webhook_url_is_refused_not_silently_polled(watch_store):
    """The boundary of "carries a webhook target": a present-but-empty string is not
    a target, and admission refuses it instead of registering a silent poll-only watch."""
    response = await _register(watch_store, url=TARGET, interval_seconds=INTERVAL, webhook_url="")

    _assert_validation_rejected(response)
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


async def _assert_hostile_watch_refused(watch_store, url: str, location: str) -> None:
    """Register one hostile URL, assert the exact refusal and that nothing persisted."""
    response = await _register(watch_store, url=url, interval_seconds=INTERVAL)
    expected = (
        location
        if location
        in {"unsupported_scheme", "userinfo_refused", "private_network_target", "invalid_url", "invalid_port"}
        else f"watch URL {location} carries credential-shaped vocabulary and is refused"
    )
    _assert_watch_refused(response, expected)
    assert "SECRETVAL" not in response.text, response.text
    assert await watch_store.alist_watches() == []


@pytest.mark.parametrize(
    ("url", "location"),
    [
        ("https://watcher.example.com/feed?token=SECRETVAL", "query parameter 'token'"),
        ("https://watcher.example.com/feed?to%ken=SECRETVAL", "query parameter '[REDACTED]'"),
        ("https://watcher.example.com/feed?token%zz=SECRETVAL", "query parameter '[REDACTED]'"),
        ("https://watcher.example.com/feed?tok&#x65;n=SECRETVAL", "query parameter '[REDACTED]'"),
        ("https://watcher.example.com/feed?next=%253Ftoken%253DSECRETVAL", "query parameter '[REDACTED]'"),
        ("https://watcher.example.com/feed?token=SECRETVAL?tail", "query parameter 'token'"),
        ("https://watcher.example.com/feed?a=1&token;=SECRETVAL", "query parameter '[REDACTED]'"),
        ("https://watcher.example.com;token=SECRETVAL/feed", "authority '[REDACTED]'"),
        ("https://user%3ASECVAL9%40host/feed", "authority '[REDACTED]'"),
        ("https://watcher.example.com/feed#token=SECRETVAL", "fragment 'token'"),
        ("https://watcher.example.com/feed#section?token=SECRETVAL", "fragment '[REDACTED]'"),
        ("https://watcher.example.com/feed#tok&#x65;n=SECRETVAL", "fragment '[REDACTED]'"),
        ("https://watcher.example.com/feed?next=token=SECRETVAL", "query parameter '[REDACTED]'"),
        ("https://u%3Av%3Bx%40host.example/feed", "authority '[REDACTED]'"),
        ("https://u:a;b@evil.example/feed", "userinfo_refused"),
        ("https://watcher.example.com/feed#u:a;b@evil", "fragment '[REDACTED]'"),
        ("https://watcher.example.com/feed#next=token=SECRETVAL", "fragment '[REDACTED]'"),
        ("https://watcher.example.com/feed/token=SECRETVAL", "path '[REDACTED]'"),
    ],
)
async def test_a_watch_url_with_a_hostile_credential_name_is_refused_without_echo(watch_store, url, location):
    """Kills mutant: watch admission decoding once, wrong location or echoing an encoded name."""
    await _assert_hostile_watch_refused(watch_store, url, location)


@pytest.mark.parametrize(
    ("url", "location"),
    [
        ("/token=SECRETVAL", "unsupported_scheme"),
        ("?token=SECRETVAL", "unsupported_scheme"),
        ("./../..//token=SECRETVAL", "unsupported_scheme"),
        ("#/token=SECRETVAL", "unsupported_scheme"),
        ("#?token=SECRETVAL", "unsupported_scheme"),
        ("#./token=SECRETVAL", "unsupported_scheme"),
        ("#../token=SECRETVAL", "unsupported_scheme"),
        ("#//token=SECRETVAL", "unsupported_scheme"),
        ("#%2Ftoken=%53ECRETVAL", "unsupported_scheme"),
        ("#%0A/token=SECRETVAL", "unsupported_scheme"),
        (
            "https://receiver.example/hook#/token=SECRETVAL",
            "fragment '[REDACTED]'",
        ),
    ],
)
async def test_delimiter_prefixed_watch_urls_are_refused_without_echoing_the_value(
    watch_store, url, location
):
    """Kills mutant: watch admission short-circuiting URL-shaped or delimiter-prefixed values."""
    await _assert_hostile_watch_refused(watch_store, url, location)


async def test_a_watch_url_with_a_credential_shaped_query_param_is_refused(watch_store):
    """#660: watch URLs carrying credential-shaped query parameters are refused
    at creation, naming the parameter."""
    response = await _register(
        watch_store,
        url="https://watcher.example.com/feed?token=x",
        interval_seconds=INTERVAL,
    )

    assert response.status_code == 422, response.text
    assert "token" in response.text, response.text
    assert await watch_store.alist_watches() == []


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


@pytest.mark.parametrize(
    ("url", "expected_msg"),
    [
        (
            "https://watcher.example.com/register?q=a b",
            "watch URL carries whitespace or control characters and is refused",
        ),
        ("ftp://watcher.example.com/register", "unsupported_scheme"),
        ("notaurl", "unsupported_scheme"),
        ("https://[bad", "invalid_url"),
        ("https://user:pass@watcher.example.com/register", "userinfo_refused"),
    ],
)
async def test_watch_registration_typed_refusals_are_exact(watch_store, url, expected_msg):
    """Kills M4 formatter drift + M6 watch bypass: REST maps base literals and findings exactly."""
    response = await _register(watch_store, url=url, interval_seconds=INTERVAL)

    assert response.status_code == 422, response.text
    body = response.json()
    assert body["code"] == "validation_error"
    assert body["message"] == "Request validation failed"
    assert body["details"] == {"errors": [{"msg": expected_msg}]}
    assert await watch_store.alist_watches() == []


async def test_empty_userinfo_is_base_quiet_and_normalizes_to_host(watch_store):
    """Empty userinfo is treated as absent across REST: accepted and canonicalized."""
    response = await _register(
        watch_store, url="https://@watcher.example.com/feed?q=hello", interval_seconds=INTERVAL
    )
    assert response.status_code == 201, response.text
    body = response.json()
    assert body["url"] == "https://watcher.example.com/feed?q=hello"
