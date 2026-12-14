"""What an issue's own words entitle it to: the prose, title and field decisions.

Split from ``scripts.labels_manifest`` at the classification seam: the manifest
validates the document, this module reads it and answers the tagging questions.
"""

from __future__ import annotations

import re
from collections.abc import Mapping

from scripts.labels_manifest import (
    Family,
    Manifest,
    aliases,
    families,
    inline_pattern,
    marker,
    prose_rules,
    title_rule,
)

_TAIL = re.compile(r"\s*,\s*(?P<value>[a-z][a-z-]*)", re.IGNORECASE)
_FENCED = re.compile(r"```.*?```", re.DOTALL)
_INLINE_CODE = re.compile(r"`[^`\n]*`")
#: Words a sentence uses to say what is absent; both prose readers treat them as no evidence.
_APOSTROPHE = r"['\u2019]"
NEGATION_WORDS = (
    rf"\b(?:not|no|never|none|nothing|without|isn{_APOSTROPHE}t|aren{_APOSTROPHE}t|"
    rf"doesn{_APOSTROPHE}t|don{_APOSTROPHE}t|cannot|can{_APOSTROPHE}t|won{_APOSTROPHE}t|"
    r"out of scope|excluded|n/a)\b"
)
_NEGATIONS = re.compile(NEGATION_WORDS, re.IGNORECASE)
_SENTENCE = re.compile(r"(?<=[.!?])\s+")

#: (number, add, remove, unknown): one issue's plan.
Plan = tuple[int, frozenset[str], frozenset[str], tuple[str, ...]]


def _family_values(text: str, match: re.Match[str], family: Family) -> set[str]:
    """Every value one `field:` mention names, a comma-separated list included."""
    _prefix, values_in_family, synonyms, _single = family
    tokens = [match.group("value").lower()]
    position = match.end()
    while (tail := _TAIL.match(text, position)) is not None:
        tokens.append(tail.group("value").lower())
        position = tail.end()
    values = {synonyms.get(token, token) for token in tokens}
    return {value for value in values if value in values_in_family}


def _field_values(text: str, manifest: Manifest, unknown: list[str]) -> dict[str, set[str]]:
    """Every canonical value the text names, grouped by the family that owns it."""
    found: dict[str, set[str]] = {}
    known = families(manifest)
    for match in inline_pattern(manifest).finditer(text):
        name = match.group("field").lower()
        values = _family_values(text, match, known[name])
        if not values:
            unknown.append(f"{name} {match.group('value').lower()}")
            continue
        found.setdefault(name, set()).update(values)
    return found


def _resolve(found: Mapping[str, set[str]], manifest: Manifest) -> set[str]:
    """Family values as labels; `single` is decided once over every source."""
    labels: set[str] = set()
    for name, values in sorted(found.items()):
        prefix, _values, _synonyms, _single = families(manifest)[name]
        labels.update(f"{prefix}{value}" for value in values)
    return labels


def _prose(body: str) -> str:
    """The body with code spans and fenced blocks removed: a quoted label is a mention."""
    without_fences = _FENCED.sub("", body)
    return _INLINE_CODE.sub("", without_fences)


def _affirmed(text: str) -> str:
    """The text with every sentence carrying a negation removed: it says what is absent."""
    sentences = [sentence for line in text.splitlines() for sentence in _SENTENCE.split(line)]
    return "\n".join(sentence for sentence in sentences if not _NEGATIONS.search(sentence))


def _prose_labels(text: str, manifest: Manifest) -> set[str]:
    """Every label the prose rules name in the affirmed text, the one text point both readers share."""
    affirmed = _affirmed(text)
    found: set[str] = set()
    for name, rules in prose_rules(manifest).items():
        prefix = families(manifest)[name][0]
        for value, patterns in rules.items():
            if any(re.search(pattern, affirmed, re.IGNORECASE) for pattern in patterns):
                found.add(f"{prefix}{value}")
    return found


def _enforce_single(labels: set[str], manifest: Manifest, unknown: list[str]) -> None:
    """Drop a single-valued family that two sources filled, reporting the conflict.

    The check runs on the union of field, prose and title matches: enforcing it
    inside one source alone would let a title kind and a body kind coexist.
    """
    for name, (prefix, _values, _synonyms, single) in families(manifest).items():
        if not single:
            continue
        owned = sorted(label for label in labels if label.startswith(prefix))
        if len(owned) > 1:
            values = ",".join(label[len(prefix) :] for label in owned)
            unknown.append(f"{name} conflict ({values})")
            labels.difference_update(owned)


def _merge_prose(structured: set[str], prose: set[str], manifest: Manifest, unknown: list[str]) -> set[str]:
    """Union prose into the structured labels, yielding on any single-valued family.

    A prose word is a hint; a field line or a title type is a declaration. Letting
    the hint conflict with the declaration would drop the strong signal too.
    """
    merged = set(structured)
    for name, (prefix, _values, _synonyms, single) in families(manifest).items():
        owned = {label for label in prose if label.startswith(prefix)}
        if not single:
            merged |= owned
            continue
        if any(label.startswith(prefix) for label in structured):
            continue
        if len(owned) > 1:
            values = ",".join(sorted(label[len(prefix) :] for label in owned))
            unknown.append(f"{name} conflict ({values})")
            continue
        merged |= owned
    return merged


def _scope_labels(raw: str, manifest: Manifest, unknown: list[str]) -> set[str]:
    """The area labels a `type(scope, scope):` title names, if the repo owns them."""
    _pattern, _types, scopes = title_rule(manifest)
    found: set[str] = set()
    for token in (part.strip() for part in raw.split(",")):
        if not token:
            continue
        label = scopes.get(token)
        if label is None:
            unknown.append(f"scope {token}")
            continue
        found.add(label)
    return found


def _triage(
    title: str, prose_text: str, manifest: Manifest, unknown: list[str]
) -> tuple[dict[str, set[str]], str | None, str | None]:
    """The families the body names, the kind a title type declares, and the title's scope."""
    named = _field_values(prose_text, manifest, unknown)
    pattern, types, _scopes = title_rule(manifest)
    match = pattern.match(title.strip().lower())
    if match is None:
        return named, None, None
    return named, types.get(match.group("type")), match.group("scope")


def derive_labels(*, title: str, body: str, manifest: Manifest, unknown: list[str]) -> set[str]:
    """Every label the issue's own content calls for, before history is considered."""
    text = _prose(body)
    named, mapped, scope = _triage(title, text, manifest, unknown)
    structured = _resolve(named, manifest)
    if mapped is not None:
        structured.add(mapped)
    if scope:
        structured |= _scope_labels(scope.lower(), manifest, unknown)
    found = _merge_prose(structured, _prose_labels(f"{title}\n\n{text}", manifest), manifest, unknown)
    _enforce_single(found, manifest, unknown)
    return found


def missing_fields(
    *, title: str, body: str, manifest: Manifest, carried: frozenset[str] = frozenset()
) -> tuple[str, ...]:
    """One remedy per family neither the body nor the title names, its choices derived.

    A label the issue already carries is named in the remedy, so the reader is not
    told a field is absent while its label sits on the issue.
    """
    named, mapped, _scope = _triage(title, _prose(body), manifest, [])
    if mapped is not None:
        named.setdefault("kind", set()).add(mapped)
    remedies: list[str] = []
    for name, (prefix, values, _synonyms, _single) in sorted(families(manifest).items()):
        if name in named:
            continue
        choices = "|".join(sorted(values))
        held = sorted(label for label in carried if label.startswith(prefix))
        note = f" (carries {', '.join(f'`{label}`' for label in held)})" if held else ""
        remedies.append(
            f"no {name}: field{note}; add `{name}: <{choices}>` to the body (see .github/ISSUE_TEMPLATE/)"
        )
    return tuple(remedies)


def _respect_carried(
    derived: set[str], labels: frozenset[str], manifest: Manifest, unknown: list[str]
) -> set[str]:
    """Drop a derived single-family value the issue already carries differently.

    The carried value wins and a disagreement is reported, never duplicated or
    removed; a carried alias is read as the canonical label it migrates to.
    """
    old = aliases(manifest)
    canonical = frozenset(old.get(label, label) for label in labels)
    kept = set(derived)
    for name, (prefix, _values, _synonyms, single) in families(manifest).items():
        if not single:
            continue
        carried = sorted(label for label in canonical if label.startswith(prefix))
        wanted = sorted(label for label in kept if label.startswith(prefix))
        if not carried or not wanted:
            continue
        kept.difference_update(wanted)
        if set(wanted) != set(carried):
            derived_values = ",".join(label[len(prefix) :] for label in wanted)
            unknown.append(f"{name} conflict (carried {','.join(carried)}, derived {derived_values})")
    return kept


def plan_issue(*, number: int, title: str, body: str, labels: frozenset[str], manifest: Manifest) -> Plan:
    """What to add, what to migrate away, and the tokens no vocabulary owns."""
    unknown: list[str] = []
    derived = derive_labels(title=title, body=body, manifest=manifest, unknown=unknown)
    derived = _respect_carried(derived, labels, manifest, unknown)
    old = aliases(manifest)
    carried = frozenset(label for label in labels if label in old)
    migrated = frozenset(old[label] for label in carried)
    add = (derived | migrated) - labels
    if add or carried:
        add = add | {marker(manifest)}
    return (number, frozenset(add), carried, tuple(sorted(unknown)))
