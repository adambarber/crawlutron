"""Render the event-time labeler config from the manifest, and the V8 subset it may use.

The labeler action requires EVERY entry of a label to match, so one label is one
alternation, and every alternative must survive V8 RegExp.
"""

from __future__ import annotations

import re

from scripts.labels_classify import NEGATION_WORDS
from scripts.labels_manifest import Manifest, families, prose_rules, title_rule
from utils.paths import REPO_ROOT

LABELER = REPO_ROOT / ".github" / "labeler.yml"

#: Constructs V8 RegExp (the action's engine) does not accept, and what each one is.
_UNPORTABLE: tuple[tuple[str, str], ...] = (
    ("(?P<", "a Python named group"),
    ("(?P=", "a Python named backreference"),
    ("(?<=", "a lookbehind"),
    ("(?<!", "a lookbehind"),
    ("\\K", "the \\K reset"),
    ("(?>", "an atomic group"),
    ("(?#", "a comment group"),
    ("(?(", "a conditional group"),
    ("\\p{", "a unicode property escape (the action passes no u flag)"),
    ("\\P{", "a unicode property escape (the action passes no u flag)"),
    ("\\A", "the \\A anchor"),
    ("\\Z", "the \\Z anchor"),
    ("\\z", "the \\z anchor"),
    ("\\G", "the \\G anchor"),
)
#: Shapes V8 lacks that a plain needle cannot express.
_UNPORTABLE_SHAPES: tuple[tuple[re.Pattern[str], str], ...] = (
    (re.compile(r"\(\?[aiLmsux]+[):]"), "inline flags"),
    (re.compile(r"(?:\*|\+|\?|\{\d+(?:,\d*)?\})\+"), "a possessive quantifier"),
)
#: The `/pattern/flags` form the action reads as a delimited regex.
_DELIMITED = re.compile(r"^/(.+)/([a-z]*)$", re.DOTALL)
#: V8 has no lookbehind, so a negation is excluded by consuming the line from its
#: start: the guard fails when that line carries a negation anywhere.
_NEGATION_GUARD = rf"(?:^|\n)(?![^\n]*{NEGATION_WORDS})[^\n]*?"


def labeler_pattern(entry: str) -> str:
    """The regex one action entry runs: its delimited body, or the entry itself."""
    match = _DELIMITED.match(entry)
    return match.group(1) if match else entry


def unportable_reason(pattern: str) -> str | None:
    """What V8 RegExp would refuse or misread in this pattern; None when it is portable."""
    for needle, reason in _UNPORTABLE:
        if needle in pattern:
            return reason
    for shape, reason in _UNPORTABLE_SHAPES:
        if shape.search(pattern):
            return reason
    return None


def _guarded(pattern: str) -> str:
    """One prose alternative that cannot match on a line carrying a negation."""
    return f"(?:{_NEGATION_GUARD}(?:{pattern}))"


def _type_pattern(token: str) -> str:
    """A conventional title type, anchored where the action's title begins the text."""
    return "^" + re.escape(token) + r"(?:\([^)]*\))?!?:"


def _scope_pattern(token: str) -> str:
    """One token of the title's parenthesised scope list, first or comma-separated."""
    return r"^[a-z]+\((?:[^)]*,\s*)?" + re.escape(token) + r"(?:\s*,|\s*\))"


def _grouped(manifest: Manifest) -> dict[str, list[str]]:
    """Every label the action may add, with its alternatives in declared order.

    Prose patterns come first (path anchors lead their own list), then the title
    tokens the manifest already declares for that label.
    """
    grouped: dict[str, list[str]] = {}
    for family, rules in prose_rules(manifest).items():
        prefix = families(manifest)[family][0]
        for value, patterns in rules.items():
            grouped.setdefault(f"{prefix}{value}", []).append(_guarded("|".join(patterns)))
    _pattern, types, scopes = title_rule(manifest)
    for token, label in types.items():
        grouped.setdefault(label, []).append(_type_pattern(token))
    for token, label in scopes.items():
        grouped.setdefault(label, []).append(_scope_pattern(token))
    return grouped


def render_labeler(manifest: Manifest) -> str:
    """The whole labeler config text: one quoted entry per label, a pure function of the manifest."""
    lines = [
        "# Generated from .github/labels.yml by `python -m scripts.labels --render`; do not edit.",
        "# One entry per label: the action requires EVERY entry to match, so a label's",
        "# alternatives are one alternation here, never several entries.",
        "",
    ]
    for label, alternatives in sorted(_grouped(manifest).items()):
        joined = "|".join(alternatives).replace("'", "''")
        lines.append(f'"{label}":')
        lines.append(f"  - '/(?:{joined})/i'")
    return "\n".join(lines) + "\n"
