"""Shared nested-secret, punctuation-prefix and idempotence shapes for redaction rows (#2386)."""

from __future__ import annotations

import string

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

#: Malformed-percent prefixes over every roster name (#2386).
MALFORMED_SECRET_QUERIES = tuple(
    query for name in sorted(SECRET_NAME_ROSTER) for query in (f"x%{name}=SECVAL7", f"q=a%{name}=SECVAL7")
)

#: Malformed-percent quiet rows: admitted and byte-identical (#2386).
MALFORMED_QUIET_QUERIES = ("%zzmode=grid", "%2Fmode%3Dgrid")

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
    for escape in INVALID_UTF8_ESCAPES:
        queries.append(f"x{escape}{name}=SECVAL7")
        queries.append(f"{name[:middle]}{escape}{name[middle:]}=SECVAL7")
    return tuple(queries)


def invalid_utf8_insertion_queries() -> tuple[str, ...]:
    """Every invalid-UTF-8 insertion query for the named credential rows."""
    return tuple(
        query
        for name in ("card_number", "cardnumber", "api_key")
        for query in malformed_insertion_queries(name)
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
