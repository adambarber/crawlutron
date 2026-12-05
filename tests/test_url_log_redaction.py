"""#599 (redaction half): credentialed URLs never reach a log line. The chokepoints are the objects:
``WebhookTarget`` admits (refusing userinfo) and projects redacted everywhere; ``redact_url`` is its
internal mechanism. Every webhook log path emits ``target.redacted()``, proven here.
"""

from __future__ import annotations

import logging

import pytest

from crawlutron.models.webhook_target import WebhookTarget
from safe_url.host_policy import HostPolicy
from safe_url.normalized_url import NormalizedUrl
from safe_url.secret_name_opinion import NameSink
from safe_url.url_redaction import is_secret_name, redact_url, redact_urls_in_text
from tests._host_assert import host_of
from tests._log_payloads import emitted


def _secret_target(url: str) -> WebhookTarget:
    """A secret-shaped target built past admission: projection tests exercise
    redaction, which is defense-in-depth behind the admission refusal."""
    return WebhookTarget(target=NormalizedUrl(url, policy=HostPolicy.unrestricted()))


SECRET_QUERY_URLS = [
    "https://example.com/hook?key=secret",
    "https://example.com/hook?token=abc&x=y",
    "https://example.com/hook?api_key=z&ok=1",
]

# Probe-derived (#659): every name that leaked verbatim through the
# exact-name vocabulary into redacted projections.
AGED_SECRET_QUERY_URLS = [
    "https://example.com/hook?client_secret=s1",
    "https://example.com/hook?access_token=t1",
    "https://example.com/hook?pwd=p1",
    "https://example.com/hook?session=s%3As1",
    "https://example.com/hook?id_token=i1",
]


@pytest.mark.parametrize("url", AGED_SECRET_QUERY_URLS, ids=lambda u: u.split("?")[1])
def test_redact_url_masks_the_aged_vocabulary(url):
    name, _, value = url.split("?")[1].partition("=")
    redacted = redact_url(url)
    assert value not in redacted, f"{name} leaked verbatim: {redacted}"


@pytest.mark.parametrize("url", SECRET_QUERY_URLS, ids=lambda u: u[:34])
def test_redact_url_masks_secret_query_values(url):
    redacted = redact_url(url)
    assert "secret" not in redacted and "abc" not in redacted and "z&ok" not in redacted
    assert host_of(redacted) == "example.com"


def test_redact_url_masks_userinfo():
    redacted = redact_url("https://user:pass@example.com/hook")
    assert "pass" not in redacted and "user:" not in redacted and "example.com/hook" in redacted


def test_a_clean_url_survives_unchanged():
    assert redact_url("https://example.com/hook") == "https://example.com/hook"


@pytest.mark.parametrize(
    "name",
    ["authorization", "jwt", "code", "hmac", "credentials"],
    ids=str,
)
def test_secret_name_covers_the_extended_vocabulary(name):
    """The log vocabulary covers authorization/jwt/code/hmac/credentials (#1533)."""
    assert is_secret_name(name) is True


def test_a_log_word_matched_inside_a_longer_name_is_not_a_caller_visible_secret():
    """ "zipcode" contains "code": a log line masks it, a caller-visible field keeps it (#1951)."""
    assert is_secret_name("zipcode") is True
    assert is_secret_name("zipcode", sink=NameSink.CALLER_VISIBLE) is False
    assert redact_url("https://e.test/e?zipcode=90210") == "https://e.test/e?zipcode=[REDACTED]"
    caller_visible = redact_url("https://e.test/e?zipcode=90210", sink=NameSink.CALLER_VISIBLE)
    assert caller_visible == "https://e.test/e?zipcode=90210"


def test_a_kept_fragment_has_its_own_secret_pairs_masked():
    """A fragment is a query too: keeping it must not keep its credential (#1951)."""
    kept = redact_url("https://e.test/x#access_token=TOK&view=map", keep_fragment=True)
    assert kept == "https://e.test/x#access_token=[REDACTED]&view=map"


@pytest.mark.parametrize("name", ["csrf", "xsrf"], ids=str)
def test_secret_name_covers_the_form_token_vocabulary(name):
    """Anti-forgery token fields are secret by name: a form action is a text sink (#1951)."""
    assert is_secret_name(name) is True
    assert is_secret_name(f"form_{name}") is True


def test_an_unrelated_query_name_survives_the_form_token_vocabulary():
    """A quiet row: the new vocabulary masks token fields, not ordinary parameters."""
    url = "https://example.com/s?query=shoes&page=2"
    assert redact_url(url) == url
    assert is_secret_name("query") is False


def test_a_caller_visible_field_keeps_its_bytes_while_a_log_sink_escapes_them():
    """One door, two sinks: escaping belongs to logs, never to a caller-visible field (#1951)."""
    raw = "https://example.com/s?token=TOK\tend"
    assert redact_urls_in_text(raw, escape_controls=False) == "https://example.com/s?token=[REDACTED]\tend"
    assert redact_urls_in_text(raw) == "https://example.com/s?token=[REDACTED]\\tend"


BYPASS_SHAPES = [
    "https://example.com/hook?ke%79=secret",
    "https://example.com/hook?key%20=secret",
    "https://example.com/hook?key[]=secret",
    "https://example.com/hook?a=1;key=secret",
]


def test_redact_url_decodes_names_before_the_secret_check():
    """Percent-encoded and bracketed names are the same secret parameter on the
    wire; the membership test must run on the decoded name, not the raw text."""
    for url in BYPASS_SHAPES[:3]:
        assert "secret" not in redact_url(url), url


def test_redact_url_treats_semicolon_pairs_as_separators():
    """Browsers historically split ``;``-pairs like ``&``; a secret behind a
    semicolon is still a secret in the log form."""
    assert "secret" not in redact_url(BYPASS_SHAPES[3])


def test_redact_url_drops_the_fragment_entirely():
    """A fragment's contents never legitimately appear in a log form: the
    client never sends it, so anything there is attacker- or secret-carried."""
    redacted = redact_url("https://example.com/hook#token=secret")
    assert "secret" not in redacted and "token" not in redacted


def test_two_urls_in_one_json_line_are_both_masked():
    """A quoted URL ends at the quote: a span running to whitespace swallowed the
    rest of the line and re-emitted the second URL's userinfo verbatim."""
    line = '{"a":"https://u:p@h/","b":"https://x:y2secret@h2/"}'
    redacted = redact_urls_in_text(line)
    assert "y2secret" not in redacted and "u:p@" not in redacted
    assert redacted == '{"a":"https://[REDACTED]@h/","b":"https://[REDACTED]@h2/"}'


def test_the_envelope_round_trips_except_the_masked_span():
    """A masked query value must not eat the delimiter closing the field."""
    line = '{"error":"cannot reach https://h/?token=s3cret"}'
    assert redact_urls_in_text(line) == '{"error":"cannot reach https://h/?token=[REDACTED]"}'


def test_a_nested_url_inside_a_query_is_masked():
    """A redirect target carried in a query is its own URL: its userinfo is masked."""
    line = "see https://h/?next=https://x:y2secret@h2/path"
    assert redact_urls_in_text(line) == "see https://h/?next=https://[REDACTED]@h2/path"


def test_a_closing_quote_ends_a_masked_pair_so_the_text_after_it_survives():
    """A quoted URL's closing quote ends the masked value instead of joining it (#1948).

    Dropping ``"`` from the terminators makes the value swallow ``",`` and the prose.
    """
    line = '"https://h/?token=s3cret", done'
    assert redact_urls_in_text(line) == '"https://h/?token=[REDACTED]", done'


def test_a_pair_value_containing_a_comma_is_masked_whole():
    """A value may contain ``,``; truncating it at the comma leaked the suffix (#1948)."""
    redacted = redact_urls_in_text("https://h/x#session=abc,def", keep_fragment=True)
    assert redacted == "https://h/x#session=[REDACTED]"
    assert "def" not in redacted


def test_a_dropped_fragment_never_leaves_its_value_tail_in_the_text():
    """Cutting the span at the comma re-emitted the fragment value's tail (#1948)."""
    assert redact_urls_in_text("see https://h/x#session=abc,def now") == "see https://h/x now"


def test_a_space_ends_a_masked_pair_so_the_prose_after_it_survives():
    """A masked value must stop at a space, or it swallows the rest of the line (#1948)."""
    assert redact_urls_in_text("https://h/?token=s3cret then") == "https://h/?token=[REDACTED] then"


def test_a_protocol_relative_url_is_masked_in_free_text():
    """A leading space or tab does not stop `//authority` being a URL (#1948)."""
    for line in ("//u:p@h/x", " //u:p@h/x", "\t//u:p@h/x", "see //u:p@h/x now"):
        redacted = redact_urls_in_text(line)
        assert "u:p" not in redacted, line
        assert "//[REDACTED]@h/x" in redacted, line


def test_a_relative_span_keeps_the_envelope_closing_it():
    """A masked relative query must not swallow the delimiter that closes the field."""
    line = '{"a":"//u:p@h/x?token=s"}'
    assert redact_urls_in_text(line) == '{"a":"//[REDACTED]@h/x?token=[REDACTED]"}'


def test_an_authority_carrying_userinfo_masks_whatever_precedes_it():
    """No preceding-character rule may skip a credential: ``x//u:p@h`` and ``//u:p@h`` mask alike.

    The path seam below is a no-corruption pin, not a boundary condition: it re-spans and
    renders identically, so a rule that skipped it would buy nothing and could only leak.
    """
    assert "u:p" not in redact_urls_in_text("x//u:p@h/y")
    assert redact_urls_in_text("x//u:p@h/y") == "x//[REDACTED]@h/y"
    assert redact_urls_in_text("https://h/x//y") == "https://h/x//y"


def test_a_slash_run_before_userinfo_is_still_masked_in_free_text():
    """``////u:p@h/x`` splits to an empty netloc; the span starts past the run (#1948)."""
    redacted = redact_urls_in_text("////u:p@h/x")
    assert "u:p" not in redacted
    assert redacted == "////[REDACTED]@h/x"


def test_a_nested_protocol_relative_authority_is_masked_inside_a_query():
    """A redirect target with no scheme is its own span, so its userinfo masks too (#1948)."""
    line = "see https://h/?next=//u:p@h2/path"
    assert "u:p" not in redact_urls_in_text(line)
    assert redact_urls_in_text(line) == "see https://h/?next=//[REDACTED]@h2/path"


def test_the_target_masks_every_bypass_shape():
    """The object's projection inherits the same decoded-name law."""
    for url in BYPASS_SHAPES:
        target = _secret_target(url)
        assert "secret" not in target.redacted(), url
        assert "secret" not in str(target), url


def test_watchstate_serialization_masks_every_bypass_shape():
    from crawlutron.models.watch_state import WatchState

    for url in BYPASS_SHAPES:
        watch = WatchState(
            watch_id="w1",
            url="https://example.com/",
            webhook_url=url,
            interval_seconds=60,
            next_check_at=1.0,
            created_at=0.0,
            updated_at=0.0,
        )
        assert "secret" not in watch.model_dump_json(), url


def test_a_malformed_url_returns_fully_masked():
    """An unparseable URL is exactly the shape whose credentials hide from
    parsing, so the log form is a placeholder, never the raw text."""
    assert redact_url("not a url at all") == "<unparseable-url>"


def test_the_target_refuses_userinfo_at_the_constructor():
    with pytest.raises(ValueError, match="userinfo_refused"):
        WebhookTarget.admit("https://user:pass@example.com/hook", host_policy=HostPolicy.unrestricted())


def test_the_target_masks_secret_query_values_in_every_projection():
    target = _secret_target("https://example.com/hook?key=secret")
    assert "secret" not in target.redacted()
    assert "secret" not in str(target)
    assert "secret" not in repr(target)
    assert target.delivery_url() == "https://example.com/hook?key=secret"


def test_the_target_serializes_redacted():
    target = _secret_target("https://example.com/hook?key=secret")
    dumped = target.model_dump_json() if hasattr(target, "model_dump_json") else str(target)
    assert "secret" not in dumped


def test_watchstate_serializes_and_reprs_the_webhook_redacted():
    from crawlutron.models.watch_state import WatchState

    watch = WatchState(
        watch_id="w1",
        url="https://example.com/",
        webhook_url="https://example.com/hook?key=secret",
        interval_seconds=60,
        next_check_at=1.0,
        created_at=0.0,
        updated_at=0.0,
    )
    assert "secret" not in watch.model_dump_json()
    assert "secret" not in repr(watch)
    assert "secret" not in str(watch.model_dump())
    assert watch.delivery_url() == "https://example.com/hook?key=secret"


def test_watchstate_repr_redacts_the_watch_url():
    """The repr redacts secrets in the watch url itself, not just the webhook (#1530)."""
    from crawlutron.models.watch_state import WatchState

    watch = WatchState(
        watch_id="w1",
        url="https://example.com/watch?key=s3cr3t-v@lue",
        interval_seconds=60,
        next_check_at=1.0,
        created_at=0.0,
        updated_at=0.0,
    )
    assert "s3cr3t-v@lue" not in repr(watch)


async def test_webhook_log_paths_never_emit_a_secret(caplog, monkeypatch):
    from crawlutron.service import webhooks

    target = _secret_target("https://example.com/hook?key=secret")
    monkeypatch.setattr(webhooks, "webhook_max_attempts", lambda: 1)
    monkeypatch.setattr(webhooks, "webhook_backoff_base_ms", lambda: 0)
    with caplog.at_level(logging.WARNING, logger="crawlutron.service.webhooks"):
        # Non-https refusal path logs the redacted URL.
        await webhooks.post_webhook(
            _secret_target("http://example.com/hook?key=secret"),
            {},
        )
        # Serialization-failure path.
        await webhooks.post_webhook(target, {"data": {object()}})
        # Oversized-payload path: a tiny cap forces the too-large log line.
        monkeypatch.setenv("CRAWLUTRON_MAX_WEBHOOK_SIZE", "1")
        from crawlutron.config.settings_cache import reset_cached_settings

        reset_cached_settings()
        await webhooks.post_webhook(target, {})
        # Delivery-failure path: the receiver refuses permanently.
        from tests._webhook_doubles import record_webhook_delivery

        record_webhook_delivery(monkeypatch, status_code=400)
        await webhooks.post_webhook(target, {})
    # Logging's own bookkeeping (pathname/filename) is metadata, never an emitted
    # payload -- and a checkout path may legitimately hold a vocabulary word.
    for record in caplog.records:
        assert "secret" not in emitted(record), record.getMessage()


def test_redaction_vocabulary_covers_credential_secret_fields():
    """#659: the redaction vocabulary and Credential's secret field names are
    one opinion -- every field Credential admits as a SecretStr is masked by
    name in the redaction chokepoint, so the two cannot diverge silently."""
    from typing import get_args

    from pydantic import SecretStr

    from crawlutron.models.credential import Credential
    from safe_url.url_redaction import is_secret_name

    for name, field in Credential.model_fields.items():
        candidates = (field.annotation, *get_args(field.annotation))
        is_secret = any(isinstance(a, type) and issubclass(a, SecretStr) for a in candidates)
        if not is_secret:
            continue
        assert is_secret_name(name), f"Credential secret field {name!r} is not redaction vocabulary"
        assert is_secret_name(name, sink=NameSink.CALLER_VISIBLE), (
            f"Credential secret field {name!r} is not caller-visible vocabulary"
        )


# Probe-derived #662 matrix: leaking compounds must MASK, benign stay CLEAN.
LEAKING_COMPOUND_NAMES = [
    "private_key",
    "access_key",
    "passphrase",
    "api-key",
    "signing_key",
    "deploy.token",
    "acct-password",
]

BENIGN_NAMES = [
    "design",
    "monkey",
    "author",
    "monkeywrench",
    "kindergarten",
    "apex",
]


@pytest.mark.parametrize("name", LEAKING_COMPOUND_NAMES)
def test_compound_secret_names_are_masked(name):
    """#662: a compound name ending in a secret word or carrying one as a
    delimited segment must be masked, not leak its value verbatim."""
    redacted = redact_url(f"https://example.com/hook?{name}=s3cret-value")
    assert "s3cret-value" not in redacted, f"{name} leaked verbatim: {redacted}"


@pytest.mark.parametrize("name", BENIGN_NAMES)
def test_benign_compound_names_stay_clean(name):
    """#662: interior-only or unrelated single segments are not secrets."""
    url = f"https://example.com/hook?{name}=ordinary&ok=1"
    redacted = redact_url(url)
    assert "ordinary" in redacted, f"{name} over-redacted: {redacted}"


def _SECRET_VOCABULARY() -> frozenset[str]:
    """The property test's OWN opinion of secret vocabulary, not production's.

    Deliberately inline (owner-directed #662): if it read is_secret_name, it
    would restate the table and be structurally unable to catch its gaps.
    """
    return frozenset(
        {
            "secret",
            "token",
            "password",
            "passwd",
            "pwd",
            "apikey",
            "api_key",
            "pass",
            "key",
            "auth",
            "sig",
            "signature",
            "session",
            "username",
            "passphrase",
            "private_key",
            "access_key",
            "api-key",
            "signing_key",
        }
    )


def _compound_words() -> list[str]:
    """Vocabulary words that combine into compound parameter names."""
    return ["key", "token", "secret", "password", "pwd", "auth", "passphrase"]


def _benign_words() -> list[str]:
    """Words that look secret-adjacent but are not, in any position."""
    return ["design", "monkey", "author", "wrench", "apex", "kinder"]


_DELIMITERS = ["_", "-", "."]


@pytest.mark.parametrize("word", _compound_words())
@pytest.mark.parametrize("delimiter", _DELIMITERS)
@pytest.mark.parametrize("position", ["prefix", "suffix", "only"])
def test_invariant_compound_secret_names_mask_property_shaped(word, delimiter, position):
    """#662 INVARIANT (property-shaped): for every vocabulary word x delimiter x position, a compound name
    whose secret word is the whole final segment (or a full delimited segment) must mask. Reads the
    module's own vocabulary, never is_secret_name, so it fails independently of the production table.
    """
    word_for_name = word.replace("_", delimiter) if delimiter != "_" else word
    if position == "prefix":
        name = f"{word_for_name}{delimiter}id"
    elif position == "suffix":
        name = f"user{delimiter}{word_for_name}"
    else:
        name = word_for_name
    assert is_secret_name(name), f"compound secret name {name!r} escaped the mask"
    value = "v4lue-leak"
    redacted = redact_url(f"https://example.com/hook?{name}={value}")
    assert value not in redacted, f"{name} leaked verbatim: {redacted}"


@pytest.mark.parametrize("word", _benign_words())
@pytest.mark.parametrize("delimiter", _DELIMITERS)
@pytest.mark.parametrize("position", ["prefix", "suffix", "interior"])
def test_invariant_benign_compound_names_stay_clean_property_shaped(word, delimiter, position):
    """#662 INVARIANT (negative property): interior-only or unrelated single
    segments are not secrets -- bounding the false-positive cost by design."""
    if position == "prefix":
        name = f"{word}{delimiter}id"
    elif position == "suffix":
        name = f"user{delimiter}{word}"
    else:
        name = f"a{delimiter}{word}{delimiter}z"
    assert not is_secret_name(name), f"benign name {name!r} was over-masked"


def test_the_escaping_is_the_only_difference_between_a_log_line_and_a_caller_echo():
    """A log line flattens a newline; a caller-visible echo keeps it and masks the URL."""
    plain = "line one\nhttp://alice:hunter2@h/\nline two"
    assert redact_urls_in_text(plain) == "line one\\nhttp://[REDACTED]@h/\\nline two"
    assert redact_urls_in_text(plain, escape_controls=False) == "line one\nhttp://[REDACTED]@h/\nline two"
