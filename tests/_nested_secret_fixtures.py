"""Shared nested-secret, punctuation-prefix and idempotence shapes for redaction rows (#2386)."""

from __future__ import annotations

import string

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
