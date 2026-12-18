"""Shared nested-secret query shapes for the redaction rows (#2386)."""

from __future__ import annotations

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
