"""Shared nested-secret, punctuation-prefix and idempotence shapes for redaction rows (#2386)."""

from __future__ import annotations

import string
from html import escape
from urllib.parse import unquote

from crawlutron_extract import extract, extract_records
from crawlutron_extract.schema import FieldKind, FieldSpec, Schema
from safe_url.secret_name_opinion import SECRET_NAME_ROSTER

NESTED_SECRET_SHAPES = [
    ("x%3Ftoken%3Dabc=1", "https://e.test/p?[REDACTED]"),
    ("x%3F%2574oken%3Dabc=1", "https://e.test/p?[REDACTED]"),
    ("x%3F%252574oken%3Dabc=1", "https://e.test/p?[REDACTED]"),
    ("x%3Dtoken%3Dabc=1", "https://e.test/p?[REDACTED]"),
    ("%3Dtoken%3Dabc=1", "https://e.test/p?[REDACTED]"),
    ("x%2Ftoken%3Dabc=1", "https://e.test/p?[REDACTED]"),
    ("x%3Atoken%3Dabc=1", "https://e.test/p?[REDACTED]"),
    ("x%3Dtoken%3Dabc", "https://e.test/p?x=token=[REDACTED]"),
    ("q=%3Dtoken%3Dabc", "https://e.test/p?q==token=[REDACTED]"),
    ("q=a%3Dtoken%3Dabc", "https://e.test/p?q=a=token=[REDACTED]"),
    ("q=a%3Dtoken%3Dabc=1", "https://e.test/p?q=a=token=[REDACTED]"),
    ("q=a=token=abc", "https://e.test/p?q=a=token=[REDACTED]"),
    ("q==token=abc", "https://e.test/p?q==token=[REDACTED]"),
    ("q=x%3Dtoken%3Dabc", "https://e.test/p?q=x=token=[REDACTED]"),
]

#: Every ASCII punctuation character is a name-segment boundary (#2386).
PUNCTUATION_CHARS = tuple(string.punctuation)

_PUNCTUATION_ENCODED = tuple(f"%{ord(char):02X}" for char in PUNCTUATION_CHARS)

PUNCTUATION_PREFIXES = PUNCTUATION_CHARS + _PUNCTUATION_ENCODED

SECRET_NAMES = ("token", "key", "pass")

PUNCTUATION_LEAK_CASES = tuple((prefix, name) for prefix in PUNCTUATION_PREFIXES for name in SECRET_NAMES)


def punctuation_leak_queries(prefix: str, name: str) -> tuple[str, str]:
    """The name-prefixed and value-nested punctuation leak shapes for one prefix and name."""
    return (f"x{prefix}{name}=SECVAL7", f"q=a{prefix}{name}=SECVAL7")


QUIET_QUERIES = ("x%2Fmode%3Dgrid", "x%3Amode%3Dgrid", ";mode=grid")

#: Canonical query text for the quiet punctuation rows after ``NormalizedUrl`` admission.
QUIET_PUNCTUATION_CANONICAL = {
    "x%2Fmode%3Dgrid": "x%2Fmode%3Dgrid=",
    "x%3Amode%3Dgrid": "x%3Amode%3Dgrid=",
    ";mode=grid": "%3Bmode=grid",
}


def expected_punctuation_secret(prefix: str, name: str, query: str) -> str:
    """The exact secret parameter name a punctuation-prefixed query reports."""
    if prefix in {"&", ";", "="}:
        return name
    if query.startswith("q=") and prefix in {"?", "%23", "%26", "%3B", "%3D", "%3F"}:
        return name
    decoded = unquote(prefix) if prefix.startswith("%") else prefix
    if prefix == "+":
        decoded = " "
    stem = "x" if query.startswith("x") else "a"
    return f"{stem}{decoded}{name}"


#: Malformed-percent prefixes over every roster name (#2386).
MALFORMED_SECRET_QUERIES = tuple(
    query for name in sorted(SECRET_NAME_ROSTER) for query in (f"x%{name}=SECVAL7", f"q=a%{name}=SECVAL7")
)

#: Malformed-percent quiet rows: admitted and byte-identical (#2386).
MALFORMED_QUIET_QUERIES = (
    "%zzmode=grid",
    "%2Fmode%3Dgrid",
    "design%2",
    "bypass%zz",
    "shipping%2",
)

#: Invalid UTF-8 escapes in lowercase and uppercase hex, mid-name and leading insertion (#2386).
INVALID_UTF8_ESCAPES = (
    "%ca",
    "%CA",
    "%80",
    "%c0",
    "%C0",
    "%fe",
    "%FE",
    "%ff",
    "%FF",
    "%ed",
    "%ED",
    "%a0",
    "%A0",
)


def malformed_insertion_queries(name: str) -> tuple[str, ...]:
    """Leading and mid-name invalid-UTF-8 escape queries for one roster name."""
    middle = len(name) // 2
    queries: list[str] = []
    for escape_seq in INVALID_UTF8_ESCAPES:
        queries.append(f"x{escape_seq}{name}=SECVAL7")
        queries.append(f"{name[:middle]}{escape_seq}{name[middle:]}=SECVAL7")
    return tuple(queries)


def invalid_utf8_insertion_queries() -> tuple[str, ...]:
    """Every invalid-UTF-8 insertion query for all roster names (bare leading/mid-name)."""
    return tuple(query for name in sorted(SECRET_NAME_ROSTER) for query in malformed_insertion_queries(name))


#: Every roster name with ``%`` inserted at every position, bare and x-prefixed (#2386).
PERCENT_INSERTION_QUERIES = tuple(
    f"{prefix}{name[:position]}%{name[position:]}=SECVAL7"
    for name in sorted(SECRET_NAME_ROSTER)
    for position in range(len(name) + 1)
    for prefix in ("", "x")
)

#: Canonical query text for the quiet malformed rows (base valueless gets ``=``).
QUIET_CANONICAL_QUERY = {
    "%zzmode=grid": "%zzmode=grid",
    "%2Fmode%3Dgrid": "%2Fmode%3Dgrid=",
    "design%2": "design%2",
    "bypass%zz": "bypass%zz",
    "shipping%2": "shipping%2",
}


def expected_secret_name(query: str) -> str:
    """The exact parameter name a malformed-secret query refusal names."""
    if query.startswith("x%"):
        return query.rsplit("=", 1)[0]
    return query.split("=", 1)[1].rsplit("=", 1)[0]


def matrix_chunks(queries: tuple[str, ...], size: int = 120) -> tuple[tuple[str, ...], ...]:
    """Split one matrix into per-test chunks so no single test exceeds a few seconds."""
    return tuple(queries[index : index + size] for index in range(0, len(queries), size))


#: Name-embedded/value-nested secret pairs with the exact refusal name each reports.
NESTED_SECRET_REFUSALS = (
    ("x%3Ftoken%3Dabc=1", "token"),
    ("x%3F%2574oken%3Dabc=1", "token"),
    ("x%3F%252574oken%3Dabc=1", "token"),
    ("x%3Dtoken%3Dabc=1", "token"),
    ("%3Dtoken%3Dabc=1", "token"),
    ("x%2Ftoken%3Dabc=1", "x/token"),
    ("x%3Atoken%3Dabc=1", "x:token"),
    ("x%3Dtoken%3Dabc", "token"),
    ("q=%3Dtoken%3Dabc", "token"),
    ("q=a%3Dtoken%3Dabc", "token"),
    ("q=a%3Dtoken%3Dabc=1", "token"),
    ("q=a=token=abc", "token"),
    ("q==token=abc", "token"),
    ("q=x%3Dtoken%3Dabc", "token"),
)


#: Raw and percent-encoded delimiters after an already-masked value (#2386).
MASKED_VALUE_TAILS = (
    ".",
    ":",
    ",",
    ";",
    ")",
    "]",
    "}",
    ">",
    '"',
    "'",
    "|",
    "`",
    "{",
    "\\",
    "^",
    "%20",
    "%2E",
    "%3E",
    "%3B",
    "%2C",
    "%5C",
)

#: Closing-tag HTML suffix attacks after a masked value (#2386).
CLOSING_TAG_SUFFIXES = (
    '">SECVAL7</a>',
    '">SECVAL7</b>',
    '">SECVAL7</script>',
    ">>SECVAL7</a>",
    ">>SECVAL7</b>",
    ">>SECVAL7</script>",
    "'>SECVAL7</a>",
    "'>SECVAL7</b>",
)

#: Shapes whose re-redaction used to drift or inject a new URL delimiter.
IDEMPOTENCE_QUERIES = tuple(query for query, _expected in NESTED_SECRET_SHAPES) + (
    "q=a%2Btoken%3DSECVAL7",
    "q=a%2Bkey%3DSECVAL7",
    "q=a%2Btoken%3DSECVAL7=1",
    "a%2Btoken%3DSECVAL7",
    "a%2Btoken%3DSECVAL7=1",
    "q=%2574oken%3DSECVAL7",
    "%2574oken%3DSECVAL7",
    "q=a=1%23token%3DSECVAL7",
    "a=1%23token%3DSECVAL7",
    "q=a%3D1%23token%3Dabc",
    "q=a%3D1%3Ftoken%3Dabc",
    "q=a%20token%3DSECVAL7",
    "q=a+token%3DSECVAL7",
    "x%3Dtoken%3DSECVAL7=1",
)


def assert_extraction_doors(
    url: str,
    *,
    markdown: str,
    links: list[str],
    canonical: str,
    og: str,
    form: str,
    frame: str,
    link_record: str,
) -> None:
    """Assert the exact extraction doors for one URL with caller-visible masking."""
    html = f'<a href="{escape(url, quote=True)}">x</a>'
    extracted = extract(html.encode(), "text/html", url="https://e.test/")
    assert extracted.markdown == markdown
    assert [str(link) for link in extracted.links] == links
    meta_html = (
        f'<html><head><link rel="canonical" href="{escape(url, quote=True)}">'
        f'<meta property="og:url" content="{escape(url, quote=True)}">'
        "</head><body>hi</body></html>"
    ).encode()
    metadata = extract(meta_html, "text/html", url="https://e.test/").metadata
    assert (metadata["canonical_url"], metadata["og_url"]) == (canonical, og)
    form_html = (
        f'<form action="{escape(url, quote=True)}"></form><iframe src="{escape(url, quote=True)}"></iframe>'
    )
    forces = extract(form_html.encode(), "text/html", url="https://e.test/")
    assert (forces.forms[0]["action"], forces.frames[0]["src"]) == (form, frame)
    schema = Schema(record=".record", fields=(FieldSpec("link", ".link", kind=FieldKind.LINK),))
    rec_html = f'<div class="record"><a class="link" href="{escape(url, quote=True)}">l</a></div>'
    assert extract_records(rec_html, schema, url="https://e.test/").records == ({"link": link_record},)


def srcdoc_and_schema_doors(inner: str) -> tuple[str, object, object]:
    """Exact srcdoc frame, raw schema record, and escaped schema record for one inner tag."""
    frame = extract(f"<iframe srcdoc='{inner}'></iframe>".encode(), "text/html").frames[0]["srcdoc"]
    schema = Schema(record=".record", fields=(FieldSpec("s", ".f", kind=FieldKind.ATTR, attribute="srcdoc"),))
    raw_doc = f'<div class="record"><div class="f" srcdoc=\'{inner}\'></div></div>'
    escaped_doc = f'<div class="record"><div class="f" srcdoc="{escape(inner, quote=True)}"></div></div>'
    return frame, extract_records(raw_doc, schema).records, extract_records(escaped_doc, schema).records
