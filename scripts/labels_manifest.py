"""The label vocabulary and its decisions: what an issue's own words entitle it to.

`.github/labels.yml` is the one source; this module validates it once and answers
the tagging questions. Records are tuples, as the rest of ``scripts/`` records them.
"""

from __future__ import annotations

import re
from collections import Counter
from collections.abc import Iterable, Mapping
from pathlib import Path
from typing import cast

import yaml

from scripts.walk_primitives import read_file_text
from utils.paths import REPO_ROOT

MANIFEST = REPO_ROOT / ".github" / "labels.yml"
_TAIL = re.compile(r"\s*,\s*(?P<value>[a-z][a-z-]*)", re.IGNORECASE)
_FENCED = re.compile(r"```.*?```", re.DOTALL)
_INLINE_CODE = re.compile(r"`[^`\n]*`")

#: The validated manifest document, keyed as `load_config` builds it.
Manifest = dict[str, object]
#: (prefix, values, synonyms, single): one field family.
Family = tuple[str, frozenset[str], Mapping[str, str], bool]
#: (pattern, types, scopes): the Conventional-Commit title door.
TitleRule = tuple[re.Pattern[str], Mapping[str, str], Mapping[str, str]]
#: (number, add, remove, unknown): one issue's plan.
Plan = tuple[int, frozenset[str], frozenset[str], tuple[str, ...]]
#: (create, update, delete): the repository's label-object diff.
RepoSync = tuple[frozenset[str], frozenset[str], frozenset[str]]


#: The refusal type: a ValueError, aliased because `scripts/` holds no class budget.
Refusal = ValueError

#: The retired milestone label prefix: the migration is complete, but a stale
#: label must still migrate rather than read as a new family.
_MILESTONE_PREFIX = "milestone:"


def _mapping(raw: object, where: str) -> Mapping[str, object]:
    """The mapping at ``where``, refusing any other shape."""
    if not isinstance(raw, dict):
        raise Refusal(f"{where} is not a mapping")
    return {str(key): value for key, value in raw.items()}


def _text(raw: object, where: str) -> str:
    """The string at ``where``, refusing any other shape."""
    if not isinstance(raw, str):
        raise Refusal(f"{where} is not a string")
    return raw


def _strings(raw: object, where: str) -> tuple[str, ...]:
    """The list of strings at ``where``, refusing any other shape."""
    if not isinstance(raw, list):
        raise Refusal(f"{where} is not a list")
    return tuple(_text(item, where) for item in raw)


def _load_families(raw: object, allow: frozenset[str]) -> dict[str, Family]:
    """One family per declared field, its values taken from the allow-list."""
    families: dict[str, Family] = {}
    for name, entry in _mapping(raw, "fields").items():
        item = _mapping(entry, f"fields.{name}")
        prefix = _text(item.get("prefix"), f"fields.{name}.prefix")
        values = frozenset(label[len(prefix) :] for label in allow if label.startswith(prefix))
        if not values:
            raise Refusal(f"field {name!r} names no label beginning with {prefix!r}")
        synonyms = {
            key: _text(value, "synonym")
            for key, value in _mapping(item.get("synonyms"), f"fields.{name}.synonyms").items()
        }
        for old, target in synonyms.items():
            if target not in values:
                raise Refusal(f"fields.{name}.synonyms.{old} targets {target!r}, not a {prefix} value")
        families[name] = (prefix, values, synonyms, item.get("single") is True)
    if not families:
        raise Refusal("fields is empty: a tagger with no families tags nothing")
    return families


def _load_aliases(raw: object, allow: frozenset[str]) -> dict[str, str]:
    """Old name to canonical name, refusing a target outside the allow-list."""
    aliases = {key: _text(value, "alias") for key, value in _mapping(raw, "aliases").items()}
    for old, new in aliases.items():
        if new not in allow:
            raise Refusal(f"alias {old!r} targets {new!r}, which the allow-list does not name")
        if old in allow:
            raise Refusal(f"alias {old!r} is canonical too: a live label cannot be migrated away")
    return aliases


def _compile_inline(template: str, families: Mapping[str, Family]) -> re.Pattern[str]:
    """The field regex, its field alternation derived from the family names."""
    if "{fields}" not in template:
        raise Refusal("inline does not name {fields}: a hand-typed alternation cannot match the families")
    return _compiled(template.replace("{fields}", "|".join(sorted(families))), "inline")


def _compiled(pattern: str, where: str) -> re.Pattern[str]:
    """Compile a manifest-supplied pattern, refusing one the engine rejects."""
    try:
        return re.compile(pattern, re.IGNORECASE)
    except re.error as error:
        raise Refusal(f"{where} is not a valid regex: {error}") from error


def _load_title(raw: object, allow: frozenset[str]) -> TitleRule:
    """The title door, refusing a type or scope that maps to a label nobody owns."""
    item = _mapping(raw, "title")
    types = {key: _text(value, "type") for key, value in _mapping(item.get("types"), "title.types").items()}
    for token, label in types.items():
        if label not in allow:
            raise Refusal(f"title.types.{token} maps to {label!r}, which the allow-list does not name")
    scopes = {
        key: _text(value, "scope") for key, value in _mapping(item.get("scopes"), "title.scopes").items()
    }
    for token, label in scopes.items():
        if label not in allow:
            raise Refusal(f"title.scopes.{token} maps to {label!r}, which the allow-list does not name")
    return (_compiled(_text(item.get("pattern"), "title.pattern"), "title.pattern"), types, scopes)


def load_config(path: Path = MANIFEST) -> Manifest:
    """Load the manifest, refusing a source that could not be applied safely."""
    try:
        document = yaml.safe_load(read_file_text(path))
    except (OSError, yaml.YAMLError) as error:
        raise Refusal(f"{path} could not be read: {error}") from error
    raw = _mapping(document, str(path))
    labels = _mapping(raw.get("labels"), "labels")
    allow = frozenset(labels)
    specs: dict[str, tuple[str, str]] = {}
    for name, entry in labels.items():
        item = _mapping(entry, f"labels.{name}")
        specs[name] = (
            _text(item.get("color"), f"labels.{name}.color"),
            _text(item.get("description"), f"labels.{name}.description"),
        )
    marker = _text(raw.get("marker"), "marker")
    if marker not in allow:
        raise Refusal(f"marker {marker!r} is not in the allow-list, so a sync would delete it")
    protect = _mapping(raw.get("protect"), "protect")
    protected_names = frozenset(_strings(protect.get("names"), "protect.names"))
    protected_prefixes = _strings(protect.get("prefixes"), "protect.prefixes")
    families = _load_families(raw.get("fields"), allow)
    preamble = raw.get("milestone")
    retired = _MILESTONE_PREFIX
    if preamble is not None:
        declared = _mapping(preamble, "milestone")
        if declared:
            retired = _text(declared.get("prefix"), "milestone.prefix")
            if not any(label.startswith(retired) for label in allow):
                raise Refusal(f"milestone.prefix {retired!r} names no label in the allow-list")
            if retired not in protected_prefixes:
                raise Refusal(f"milestone.prefix {retired!r} is not protected, so a sync could delete it")
    return {
        "marker": marker,
        "allow": allow,
        "specs": specs,
        "families": families,
        "inline": _compile_inline(_text(raw.get("inline"), "inline"), families),
        "title": _load_title(raw.get("title"), allow),
        "aliases": _load_aliases(raw.get("aliases"), allow),
        "protected_names": protected_names,
        "protected_prefixes": protected_prefixes,
        "milestone_prefix": retired,
    }


def allow(manifest: Manifest) -> frozenset[str]:
    """The allow-list, cast because ``load_config`` built every key's shape."""
    return cast("frozenset[str]", manifest["allow"])


def specs(manifest: Manifest) -> Mapping[str, tuple[str, str]]:
    """Each label's (colour, description), as ``load_config`` validated them."""
    return cast("Mapping[str, tuple[str, str]]", manifest["specs"])


def families(manifest: Manifest) -> Mapping[str, Family]:
    """The field families, their values already filtered to the allow-list."""
    return cast("Mapping[str, Family]", manifest["families"])


def inline_pattern(manifest: Manifest) -> re.Pattern[str]:
    """The compiled field regex, its alternation derived from the families."""
    return cast("re.Pattern[str]", manifest["inline"])


def title_rule(manifest: Manifest) -> TitleRule:
    """The compiled title door and its token tables."""
    return cast("TitleRule", manifest["title"])


def aliases(manifest: Manifest) -> Mapping[str, str]:
    """Old label name to canonical name."""
    return cast("Mapping[str, str]", manifest["aliases"])


def marker(manifest: Manifest) -> str:
    """The label that records the tagger, not the human, set the label."""
    return cast("str", manifest["marker"])


def milestone_prefix(manifest: Manifest) -> str:
    """The label prefix the milestone migration moves onto the field."""
    return cast("str", manifest["milestone_prefix"])


def protects(manifest: Manifest, name: str) -> bool:
    """True when another tool owns this label's meaning, so a sync keeps it."""
    if name in cast("frozenset[str]", manifest["protected_names"]):
        return True
    prefixes = cast("tuple[str, ...]", manifest["protected_prefixes"])
    return any(name.startswith(prefix) for prefix in prefixes)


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


def _resolve(found: Mapping[str, set[str]], manifest: Manifest, unknown: list[str]) -> set[str]:
    """Family values as labels, reporting a field that holds two values at once."""
    labels: set[str] = set()
    for name, values in sorted(found.items()):
        prefix, _values, _synonyms, single = families(manifest)[name]
        if single and len(values) > 1:
            unknown.append(f"{name} conflict ({','.join(sorted(values))})")
            continue
        labels.update(f"{prefix}{value}" for value in values)
    return labels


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


def _prose(body: str) -> str:
    """The body with code spans and fenced blocks removed: a quoted label is a mention."""
    without_fences = _FENCED.sub("", body)
    return _INLINE_CODE.sub("", without_fences)


def _triage(
    title: str, body: str, manifest: Manifest, unknown: list[str]
) -> tuple[dict[str, set[str]], str | None, str | None]:
    """The families the body names, the kind a title type declares, and the title's scope."""
    named = _field_values(_prose(body), manifest, unknown)
    pattern, types, _scopes = title_rule(manifest)
    match = pattern.match(title.strip().lower())
    if match is None:
        return named, None, None
    return named, types.get(match.group("type")), match.group("scope")


def derive_labels(*, title: str, body: str, manifest: Manifest, unknown: list[str]) -> set[str]:
    """Every label the issue's own content calls for, before history is considered."""
    named, mapped, scope = _triage(title, body, manifest, unknown)
    found = _resolve(named, manifest, unknown)
    if mapped is not None:
        found.add(mapped)
    if scope:
        found |= _scope_labels(scope.lower(), manifest, unknown)
    return found


def missing_fields(*, title: str, body: str, manifest: Manifest) -> tuple[str, ...]:
    """One remedy per family neither the body nor the title names, its choices derived."""
    named, mapped, _scope = _triage(title, body, manifest, [])
    if mapped is not None:
        named.setdefault("kind", set()).add(mapped)
    remedies: list[str] = []
    for name, (_prefix, values, _synonyms, _single) in sorted(families(manifest).items()):
        if name in named:
            continue
        choices = "|".join(sorted(values))
        remedies.append(
            f"no {name}: field; add `{name}: <{choices}>` to the body (see .github/ISSUE_TEMPLATE/)"
        )
    return tuple(remedies)


def plan_issue(*, number: int, title: str, body: str, labels: frozenset[str], manifest: Manifest) -> Plan:
    """What to add, what to migrate away, and the tokens no vocabulary owns."""
    unknown: list[str] = []
    derived = derive_labels(title=title, body=body, manifest=manifest, unknown=unknown)
    old = aliases(manifest)
    carried = frozenset(label for label in labels if label in old)
    migrated = frozenset(old[label] for label in carried)
    add = (derived | migrated) - labels
    if add or carried:
        add = add | {marker(manifest)}
    return (number, frozenset(add), carried, tuple(sorted(unknown)))


def alias_carriers(manifest: Manifest, labelled: Iterable[frozenset[str]]) -> dict[str, int]:
    """How many issues still carry each old label name."""
    old = aliases(manifest)
    counts: Counter[str] = Counter()
    for labels in labelled:
        counts.update(label for label in labels if label in old)
    return dict(counts)


def sync_plan(
    repo: Mapping[str, tuple[str, str]],
    manifest: Manifest,
    carriers: Mapping[str, int],
    *,
    retired_carriers: Mapping[str, int] | None = None,
) -> RepoSync:
    """The label-object diff, refusing while an alias or a retired label has carriers.

    A protected name is never created or deleted: another tool owns whether it exists.
    """
    blocked = {name: count for name, count in sorted(carriers.items()) if count}
    if blocked:
        raise Refusal(f"alias migration is incomplete, carriers remain: {blocked}")
    allowed = allow(manifest)
    expected = specs(manifest)
    create = frozenset(name for name in allowed - frozenset(repo) if not protects(manifest, name))
    delete = frozenset(name for name in repo if name not in allowed and not protects(manifest, name))
    update = frozenset(
        name
        for name in allowed & frozenset(repo)
        if (repo[name][0].lower(), repo[name][1]) != (expected[name][0].lower(), expected[name][1])
    )
    prefix = milestone_prefix(manifest)
    still = {
        name: count
        for name, count in sorted((retired_carriers or {}).items())
        if count and name.startswith(prefix) and name in delete
    }
    if still:
        raise Refusal(f"retired labels still carried by issues: {still}")
    return (create, update, delete)
