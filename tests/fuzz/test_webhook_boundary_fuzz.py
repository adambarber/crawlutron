"""Webhook signing and target admission under a generative corpus.

No inbound verifier exists, so the boundary is the outbound wire artifact plus the two
admission doors: a fixed-shape payload-bound digest, and a declared URL law. No network.
"""

from __future__ import annotations

import hashlib
import hmac
import random
import re
from urllib.parse import parse_qsl, urlparse, urlsplit

import httpx

from crawlutron.models.webhook_target import WebhookTarget
from crawlutron.service import webhooks
from crawlutron.service.webhooks import deliver_pinned_webhook, ensure_https_webhook_url
from safe_url.host_policy import HostPolicy
from safe_url.normalized_url import refusal_literals
from safe_url.url_redaction import is_secret_name
from tests._fuzz_corpus import byte_samples, corpus, mutations, text_samples, walk, walk_async
from tests._webhook_doubles import record_webhook_delivery
from tests.fuzz._edge_table import edges

SEED = 20260504
SECRET = "fuzz-webhook-secret"
UNRESTRICTED = HostPolicy.unrestricted()
LITERALS = refusal_literals()
#: The stdlib door captured at import: the oracle must not recompute through a patched path.
_REAL_HMAC_NEW = hmac.new
_SIGNATURE = re.compile(r"sha256=[0-9a-f]{64}")
_SECRET_VOCABULARY = "credential-shaped vocabulary"
#: Typed unparseable refusal laws; their exact stems are declared, never raw URL echoes.
_UNPARSEABLE_LAWS = (
    "webhook URL carries whitespace or control characters and is refused",
    "webhook URL is not a valid URL and is refused",
    "webhook URL is malformed and is refused",
)
_SIGNATURE_HEADER = "X-Crawlutron-Webhook-Signature"
_TIMESTAMP_HEADER = "X-Crawlutron-Webhook-Timestamp"


def _payload(rng: random.Random) -> bytes:
    """Arbitrary bytes, a JSON-shaped body, or a corrupted copy of a real payload."""
    kind = rng.randrange(3)
    if kind == 0:
        return byte_samples(rng, max_len=256)
    if kind == 1:
        return ('{"results": [' + text_samples(rng, max_len=40) + "]}").encode("utf-8", "surrogatepass")
    return mutations(rng, '{"status": "ok"}', '{}",:[] 0123456789', count=1)[0].encode()


async def _deliver(posts: list[httpx.Request], payload: bytes) -> str | None:
    """POST one payload through the real delivery door, then judge the wire artifact."""
    before = len(posts)
    try:
        await deliver_pinned_webhook("https://hooks.example.com/cb", payload, host_policy=UNRESTRICTED)
    except Exception as error:
        return f"{type(error).__name__} escaped delivery for {len(payload)} bytes: {error!r}"
    if len(posts) != before + 1:
        return f"delivery did not post exactly one request ({len(posts) - before})"
    return _check_wire(posts[-1], payload)


def _check_wire(request: httpx.Request, payload: bytes) -> str | None:
    """The receiver's law: fixed-shape hex over the timestamp header and the sent body."""
    signature = request.headers.get(_SIGNATURE_HEADER, "")
    timestamp = request.headers.get(_TIMESTAMP_HEADER, "")
    if not _SIGNATURE.fullmatch(signature):
        return f"signature is not fixed-shape hex: {signature!r}"
    if request.content != payload:
        return "the signed body is not the payload the request carries"
    expected = _REAL_HMAC_NEW(
        SECRET.encode(), timestamp.encode() + b"." + payload, hashlib.sha256
    ).hexdigest()
    if signature != f"sha256={expected}":
        return "signature disagrees with the independent recomputation"
    return None


def _check_scheme(raw: str) -> str | None:
    """Exactly https admits; every other scheme refuses with a ValueError."""
    try:
        ensure_https_webhook_url(raw)
    except ValueError:
        return None if urlparse(raw).scheme != "https" else f"a legal https URL was refused: {raw!r}"
    except Exception as error:
        return f"{type(error).__name__} escaped the scheme door: {error!r}"
    if urlparse(raw).scheme != "https":
        return f"a non-https URL was admitted: {raw!r}"
    return None


def _check_admission(raw: str) -> str | None:
    """A refusal is a declared literal, unparseable law, or secret-vocabulary law."""
    try:
        target = WebhookTarget.admit(raw, host_policy=UNRESTRICTED)
    except ValueError as error:
        reason = str(error)
        if reason in LITERALS or reason.startswith(_UNPARSEABLE_LAWS) or _SECRET_VOCABULARY in reason:
            return None
        return f"refusal outside the declared laws: {reason!r}"
    except Exception as error:
        return f"{type(error).__name__} escaped target admission: {error!r}"
    query = urlsplit(target.delivery_url()).query
    if any(is_secret_name(name) for name, _ in parse_qsl(query, keep_blank_values=True)):
        return f"a credential-shaped query parameter was admitted: {target.delivery_url()!r}"
    return None


async def test_the_seeded_payloads_sign_inside_the_wire_contract(monkeypatch) -> None:
    """Twenty seeded payloads, each an independently verifiable fixed-shape signature."""
    posts = record_webhook_delivery(monkeypatch)
    monkeypatch.setenv("CRAWLUTRON_WEBHOOK_SECRET", SECRET)
    await walk_async("webhook/sign", corpus(SEED, 20, _payload), lambda payload: _deliver(posts, payload))


async def test_size_edges_sign_inside_the_wire_contract(monkeypatch) -> None:
    """The size edges: an empty body and a one-megabyte body sign and send intact."""
    posts = record_webhook_delivery(monkeypatch)
    monkeypatch.setenv("CRAWLUTRON_WEBHOOK_SECRET", SECRET)
    await walk_async(
        "webhook/sign-edges",
        [b"", b"\x00", bytes(range(256)) * 4096],
        lambda payload: _deliver(posts, payload),
    )
    signatures = [post.headers[_SIGNATURE_HEADER] for post in posts]
    assert len(set(signatures)) == len(signatures), "distinct payloads signed to one digest"


def test_the_scheme_door_admits_only_https() -> None:
    """Every checked-in URL shape either refuses or is genuinely https."""
    walk("webhook/scheme", edges("url"), _check_scheme)


def test_target_admission_refuses_only_by_declared_laws() -> None:
    """Every checked-in URL shape is a declared refusal or a clean admission."""
    walk("webhook/target", edges("url"), _check_admission)


def test_a_secret_named_query_parameter_is_refused_on_a_clean_host() -> None:
    """The vocabulary law is the only door that catches credentials in a valid URL."""
    for name in ("token", "api_key", "access_token", "password", "sig"):
        raw = f"https://hooks.example.com/cb?{name}=deadbeef"
        assert _check_admission(raw) is None, raw
        try:
            WebhookTarget.admit(raw, host_policy=UNRESTRICTED)
        except ValueError as error:
            assert _SECRET_VOCABULARY in str(error), raw
        else:
            raise AssertionError(f"a secret-named parameter was admitted: {raw}")


async def _assert_digest_reported(monkeypatch, digest) -> None:
    posts = record_webhook_delivery(monkeypatch)
    monkeypatch.setenv("CRAWLUTRON_WEBHOOK_SECRET", SECRET)
    monkeypatch.setattr(hmac, "new", lambda *args, **kwargs: digest)
    assert await _deliver(posts, b"{}") is not None


async def test_a_short_digest_is_reported(monkeypatch) -> None:
    """The signer arm bites: a digest that is not 64 hex characters is the violation."""
    await _assert_digest_reported(monkeypatch, _ShortDigest())


async def test_a_signature_that_ignores_the_payload_is_reported(monkeypatch) -> None:
    """The payload-binding arm bites: a constant digest verifies shape and nothing else."""
    await _assert_digest_reported(monkeypatch, _ConstantDigest())


def test_a_scheme_door_that_admits_http_is_reported(monkeypatch) -> None:
    """The scheme arm bites: a door blind to the scheme admits an unencrypted hop."""
    monkeypatch.setattr(webhooks, "urlparse", lambda raw: type("P", (), {"scheme": "https"})())
    assert _check_scheme("http://hooks.example.com/cb") is not None


def test_a_target_door_blind_to_secret_vocabulary_is_reported(monkeypatch) -> None:
    """The vocabulary arm bites: a door that admits any URL admits a token."""
    from safe_url.normalized_url import NormalizedUrl

    def _blind(cls, raw: str, *, host_policy) -> WebhookTarget:
        return cls(target=NormalizedUrl(raw, policy=host_policy))

    monkeypatch.setattr(WebhookTarget, "admit", classmethod(_blind))
    assert _check_admission("https://hooks.example.com/cb?token=deadbeef") is not None


def test_clean_webhook_urls_stay_quiet() -> None:
    """The two-sided control: a plain https callback draws no verdict from any door."""
    raw = "https://hooks.example.com/services/team-channel"
    assert _check_scheme(raw) is None
    assert _check_admission(raw) is None


class _ShortDigest:
    """A digest object whose hex form is not the fixed 64-character shape."""

    def hexdigest(self) -> str:
        return "abc"

    def digest(self) -> bytes:
        return b"abc"


class _ConstantDigest:
    """A digest object that would sign every payload identically."""

    def hexdigest(self) -> str:
        return "0" * 64

    def digest(self) -> bytes:
        return b"\x00" * 32
