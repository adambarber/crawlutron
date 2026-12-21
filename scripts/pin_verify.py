"""One version registry governs every workflow pin; check is offline, refresh peels upstream."""

from __future__ import annotations

import argparse
import shutil
import tomllib
from collections.abc import Callable, Sequence
from pathlib import Path

from scripts import action_snapshots as snapshots
from scripts import buildkit_pin
from scripts import pin_grammar as grammar
from scripts import upstream_pins as upstream
from scripts.toml_document import KeyPath, TextEdit, TomlInlineTable, TomlString, apply_edits, lex_document
from utils.paths import REPO_ROOT, file_bytes, write_bytes
from utils.text_lines import split_line_records

ROOT = REPO_ROOT
REGISTRY_PATH = ROOT / ".github" / "versions.toml"
SNAPSHOT_SUBDIR = snapshots.SNAPSHOT_SUBDIR
is_commit_sha = grammar.is_commit_sha

# Positional aliases keep the registry data out of a class the metrics budget seals at zero.
Pin = tuple[str, str]
PinSite = tuple[str, int, str, str, str]


def pin_version(pin: Pin) -> str:
    return pin[0]


def pin_sha(pin: Pin) -> str:
    return pin[1]


def _object(value: object, key: str) -> dict[str, object] | None:
    return grammar.object_table(value, key)


def _registry_document() -> object:
    """The parsed registry document, read fresh for one validation pass."""
    return tomllib.loads(REGISTRY_PATH.read_text(encoding="utf-8"))


def load_buildkit_pin() -> buildkit_pin.BuildKitPin:
    """The validated BuildKit pin from this module's registry path."""
    return buildkit_pin.load_pin(REGISTRY_PATH)


def load_registry() -> dict[str, Pin]:
    data = _registry_document()
    actions = _object(data, "actions")
    if actions is None:
        raise ValueError(f"{REGISTRY_PATH}: missing [actions] table")
    result: dict[str, Pin] = {}
    for name, value in actions.items():
        if not isinstance(name, str) or not isinstance(value, dict):
            raise ValueError(f"{REGISTRY_PATH}: malformed entry for {name!r}")
        version, sha = value.get("version"), value.get("sha")
        if not isinstance(version, str) or not isinstance(sha, str) or not grammar.is_commit_sha(sha):
            raise ValueError(f"{REGISTRY_PATH}: malformed version or sha for {name}")
        result[name] = (version, sha)
    return result


def discover_sources() -> list[Path]:
    workflows = ROOT.glob(".github/workflows/*.y*ml")
    actions = ROOT.glob(".github/actions/**/action.y*ml")
    return sorted({*workflows, *actions})


def _uses_site(line: str) -> tuple[str, str, str, str | None] | None:
    """Parse one guarded `uses:` site into (name, sha, ref, comment), or None."""
    parsed = grammar.parse_uses_line(line)
    if parsed is None:
        return None
    name, separator, sha = parsed.ref.partition("@")
    if not separator or not name or name.startswith("./"):
        return None
    return name, sha, parsed.ref, parsed.comment


def extract_pins(source: Path) -> list[PinSite]:
    pins: list[PinSite] = []
    for line_no, line in enumerate(source.read_text(encoding="utf-8").splitlines(), 1):
        site = _uses_site(line)
        if site is None:
            continue
        name, sha, _ref, comment = site
        pins.append(
            (
                str(source.relative_to(ROOT)),
                line_no,
                name,
                sha,
                (comment or "").removeprefix("v"),
            )
        )
    return pins


def dependency_name(action: str) -> str:
    """The `owner/repo` a possibly sub-action ref belongs to."""
    return grammar.dependency_name(action)


def action_subpath(action: str) -> str:
    """The composite sub-path of an action ref; empty for a repository root action."""
    return grammar.action_subpath(action)


def load_pairs() -> dict[str, tuple[str, ...]]:
    """The pinned-pair groups: actions that must carry one sanctioned commit."""
    data: object = tomllib.loads(REGISTRY_PATH.read_text(encoding="utf-8"))
    table = _object(data, "pairs")
    if table is None:
        return {}
    pairs: dict[str, tuple[str, ...]] = {}
    for group, members in table.items():
        if not isinstance(group, str) or not isinstance(members, list) or len(members) < 2:
            raise ValueError(f"{REGISTRY_PATH}: malformed pair group {group!r}")
        names = tuple(str(member) for member in members)
        missing = [name for name in names if name not in load_registry()]
        if missing:
            raise ValueError(f"{REGISTRY_PATH}: pair {group} names unregistered actions {missing}")
        pairs[group] = names
    return pairs


def verify_pairs(used: set[str] | None = None) -> list[str]:
    """Every pair half is registry-governed and actually used by a workflow.

    The halves are independent release trains upstream, so version equality would be a
    false law; a half with no workflow site is a dead contract a per-site check misses.
    """
    errors: list[str] = []
    registry = load_registry()
    for group, names in sorted(load_pairs().items()):
        unregistered = [name for name in names if name not in registry]
        if unregistered:
            errors.append(f"{REGISTRY_PATH.name}: pair {group} names unregistered {unregistered}")
            continue
        if used is None:
            continue
        missing = [name for name in names if name not in used]
        if missing:
            errors.append(
                f"{REGISTRY_PATH.name}: pair {group} has no workflow site for {missing}: "
                "the producer/consumer contract is broken"
            )
    return errors


def snapshot_path(action: str, sha: str, root: Path | None = None) -> Path:
    """The one snapshot path derivation, rooted at this module's ROOT by default."""
    return snapshots.snapshot_path(action, sha, ROOT if root is None else root)


def verify_pins() -> list[str]:
    registry = load_registry()
    errors: list[str] = buildkit_pin.registry_errors(_registry_document(), label=REGISTRY_PATH.name)
    used: set[str] = set()
    for source in discover_sources():
        for file, line, name, site_sha, version in extract_pins(source):
            where = f"{file}:{line}"
            try:
                dependency = dependency_name(name)
            except ValueError as error:
                errors.append(f"{where}: {error}")
                continue
            pin = registry.get(dependency)
            if pin is None:
                errors.append(f"{where}: unregistered dependency {dependency}")
                continue
            used.add(dependency)
            expected_version, expected_sha = pin
            if not grammar.is_commit_sha(site_sha):
                errors.append(f"{where}: {dependency} pin {site_sha!r} is not a commit SHA")
            elif site_sha != expected_sha:
                errors.append(f"{where}: {dependency} pins {site_sha}, registry says {expected_sha}")
            if version != expected_version:
                errors.append(
                    f"{where}: {dependency} declares {version!r}, registry says {expected_version!r}"
                )
    for dependency in sorted(set(registry) - used):
        errors.append(f"{REGISTRY_PATH.name}: dependency {dependency} is unused")
    errors.extend(verify_pairs(used))
    return errors


def pinned_sites() -> list[tuple[str, str]]:
    """Every (action, sha) site the workflow surface pins, deduplicated in walk order."""
    return [
        (name, sha)
        for source in discover_sources()
        for _file, _line, name, sha, _version in extract_pins(source)
        if grammar.is_commit_sha(sha or "")
    ]


def pinned_snapshot_set() -> set[str]:
    """Snapshot paths the sanctioned pin sites require, sub-action refs included."""
    registry = load_registry()
    paths: set[str] = set()
    for name, sha in pinned_sites():
        try:
            dependency = dependency_name(name)
        except ValueError:
            continue
        pin = registry.get(dependency)
        # An unregistered or drifting pin is refused by verify_pins; do not restate it.
        if pin is None or pin_sha(pin) != sha:
            continue
        paths.add(snapshot_path(name, sha).relative_to(ROOT).as_posix())
    return paths


def verify_snapshots() -> list[str]:
    """The vendored ``*.json`` set EQUALS the live pin set: no orphan, no missing."""
    return snapshots.verify_set(pinned_snapshot_set(), snapshots.committed_set(ROOT))


def prune_orphan_snapshots() -> list[str]:
    """Delete every vendored snapshot no live pin references; return their paths."""
    return snapshots.prune_orphans(ROOT, pinned_snapshot_set())


def peel_to_commit(dependency: str, version: str) -> str | None:
    """The commit a v<version> tag resolves to; delegated to the upstream door."""
    return upstream.peel_to_commit(dependency, version)


def parse_version(value: str) -> tuple[int, ...] | None:
    """Numeric dotted version; pre-releases and bundle-style tags are not stable."""
    return grammar.parse_version(value)


def latest_stable_tag(tags: Sequence[str]) -> str | None:
    """The greatest numeric tag; prereleases and non-version tags are ignored."""
    return grammar.latest_stable_tag(tags)


def waivers() -> dict[str, str]:
    """Intentional holds on newer releases; every entry must justify itself."""
    table = _object(tomllib.loads(REGISTRY_PATH.read_text(encoding="utf-8")), "outdated_waivers") or {}
    result: dict[str, str] = {}
    for name, reason in table.items():
        if not isinstance(name, str) or not isinstance(reason, str) or not reason.strip():
            raise ValueError(f"{REGISTRY_PATH.name}: waiver for {name!r} needs a reason")
        result[name] = reason
    return result


def registry_line(dependency: str) -> int:
    """The registry line that declares a dependency, for an actionable finding."""
    lines = REGISTRY_PATH.read_text(encoding="utf-8").splitlines()
    if dependency == buildkit_pin.DEPENDENCY:
        table = f"[{buildkit_pin.TABLE}]"
        for number, line in enumerate(lines, 1):
            if line.strip() == table:
                return number
    for number, line in enumerate(lines, 1):
        if line.lstrip().startswith(f'"{dependency}"'):
            return number
    return 0


def _freshness(
    errors: list[str],
    name: str,
    version: str,
    latest_of: Callable[[str], str | None],
) -> tuple[str, tuple[int, ...], tuple[int, ...]] | None:
    """Append any freshness failure; return latest tag and parsed versions when sound."""
    latest = latest_of(name)
    if latest is None:
        errors.append(f"{name}: cannot determine latest stable version")
        return None
    current, newest = parse_version(version), parse_version(latest)
    if current is None or newest is None:
        errors.append(f"{name}: unparseable version pair {version!r}/{latest!r}")
        return None
    return latest, current, newest


ResolvedPin = tuple[str, str, str, str, tuple[int, ...], tuple[int, ...]]


def _resolved_pins(errors: list[str], latest_of: Callable[[str], str | None]) -> list[ResolvedPin]:
    """Resolve every non-waived pin with its latest tag and parsed versions."""
    registry = load_registry()
    waived = waivers()
    known = set(registry) | {buildkit_pin.DEPENDENCY}
    for dependency in sorted(waived):
        if dependency not in known:
            errors.append(f"{REGISTRY_PATH.name}: unregistered waiver {dependency}")
    resolved: list[ResolvedPin] = []
    for name, (version, sha) in sorted(registry.items()):
        if name in waived:
            continue
        freshness = _freshness(errors, name, version, latest_of)
        if freshness is None:
            continue
        latest, current, newest = freshness
        resolved.append((name, version, sha, latest, current, newest))
    return resolved


def outdated_pins(latest_of: Callable[[str], str | None]) -> list[str]:
    """Every current pin must be the latest stable version, unless waived."""
    data = _registry_document()
    if buildkit_pin.registry_errors(data, label=REGISTRY_PATH.name):
        return buildkit_pin.registry_errors(data, label=REGISTRY_PATH.name)
    errors = buildkit_pin.outdated_errors(
        data,
        latest_of,
        waived=waivers(),
        line=registry_line(buildkit_pin.DEPENDENCY),
        label=REGISTRY_PATH.name,
    )
    for name, version, _sha, latest, current, newest in _resolved_pins(errors, latest_of):
        if newest > current:
            errors.append(
                f"{REGISTRY_PATH.name}:{registry_line(name)}: {name} is outdated: "
                f"registry {version}, latest {latest}"
            )
    return errors


def latest_version(dependency: str) -> str | None:
    """Latest stable upstream tag from the tag list, not a bundle-style release."""
    return upstream.latest_version(dependency)


def refresh_registry() -> list[str]:
    if shutil.which("gh") is None:
        return ["pin-verify refresh requires gh on PATH"]
    data = _registry_document()
    schema_errors = buildkit_pin.registry_errors(data, label=REGISTRY_PATH.name)
    if schema_errors:
        return schema_errors
    errors: list[str] = []
    for dependency, pin in sorted(load_registry().items()):
        version, expected_sha = pin
        actual = peel_to_commit(dependency, version)
        if actual is None:
            errors.append(f"{REGISTRY_PATH.name}: cannot peel {dependency} v{version}")
        elif actual != expected_sha:
            errors.append(
                f"{REGISTRY_PATH.name}: {dependency} v{version} peels to {actual}, "
                f"registry says {expected_sha}"
            )
    errors.extend(
        buildkit_pin.upstream_errors(
            load_buildkit_pin(),
            upstream.resolve_annotated_tag_tree,
            label=REGISTRY_PATH.name,
        )
    )
    return errors


def _registry_edits(text: str, changes: dict[str, tuple[str, str, str, str]], label: str) -> list[TextEdit]:
    """Replace only the typed version/sha literals of changed registry entries."""
    document = lex_document(text, label)
    edits: list[TextEdit] = []
    for name, (_old_v, _old_sha, new_v, new_sha) in changes.items():
        kvs = document.find(KeyPath(("actions", name)))
        if not kvs:
            raise ValueError(f"{label}: [actions] inline entry {name!r} is missing")
        table = kvs[0].value
        entries = table.entries if isinstance(table, TomlInlineTable) else ()
        fields = {entry.path.segments[0]: entry for entry in entries if len(entry.path.segments) == 1}
        for field, value in (("version", new_v), ("sha", new_sha)):
            entry_value = fields[field].value
            if isinstance(entry_value, TomlString):
                edits.append(TextEdit(entry_value.span, f'"{value}"'))
    return edits


def _rewrite_registry(changes: dict[str, tuple[str, str, str, str]]) -> None:
    text = file_bytes(REGISTRY_PATH).decode("utf-8")
    label = REGISTRY_PATH.name
    edits = _registry_edits(text, changes, label)
    write_bytes(REGISTRY_PATH, apply_edits(text, edits, label).encode("utf-8"))


def _rewrite_sites(changes: dict[str, tuple[str, str, str, str]]) -> None:
    by_dependency = {name: (new_v, new_sha) for name, (_v, _s, new_v, new_sha) in changes.items()}
    for source in discover_sources():
        records = split_line_records(file_bytes(source).decode("utf-8"))
        updated = False
        lines: list[str] = []
        for record in records:
            line = record.content
            ending = record.ending.text if record.ending is not None else ""
            site = _uses_site(line)
            if site is not None:
                name, _sha, ref, comment = site
                try:
                    dependency = dependency_name(name)
                except ValueError:
                    dependency = ""
                if dependency in by_dependency:
                    new_v, new_sha = by_dependency[dependency]
                    line = line.replace(ref, f"{name}@{new_sha}", 1)
                    if comment is not None:
                        line = line.replace(comment, f"v{new_v}", 1)
                    else:
                        line = f"{line} # v{new_v}"
                    updated = True
            lines.append(line + ending)
        if updated:
            write_bytes(source, "".join(lines).encode("utf-8"))


def _vendor_snapshots() -> list[str]:
    """Regenerate every snapshot through the vendorer; late import avoids a cycle."""
    from scripts import vendor_action_snapshots

    return [] if vendor_action_snapshots.main() == 0 else ["bump: vendoring the new snapshots failed"]


def bump(
    latest_of: Callable[[str], str | None],
    peel: Callable[[str, str], str | None],
    dry_run: bool = False,
    vendor: Callable[[], list[str]] = _vendor_snapshots,
) -> list[str]:
    """Auto-bump every non-waived outdated pin to its authentic latest commit.

    Vendoring, then pruning against the landed pin set, then the set check all run
    here, so no caller can opt out of the snapshot invariant.
    """
    errors: list[str] = []
    resolved = _resolved_pins(errors, latest_of)
    if errors:
        return errors
    changes: dict[str, tuple[str, str, str, str]] = {}
    for name, version, sha, latest, current, newest in resolved:
        if newest <= current:
            continue
        commit = peel(name, latest)
        if commit is None or not grammar.is_commit_sha(commit):
            errors.append(f"{name}: cannot peel v{latest} to a commit")
            continue
        changes[name] = (version, sha, latest, commit)
    if errors:
        return errors
    for name, (old_v, old_sha, new_v, new_sha) in changes.items():
        print(f"{name}: v{old_v}@{old_sha} -> v{new_v}@{new_sha}")
    if dry_run:
        return errors
    _rewrite_registry(changes)
    _rewrite_sites(changes)
    vendor_errors = vendor()
    if not vendor_errors:
        for relative in prune_orphan_snapshots():
            print(f"pruned orphan snapshot {relative}")
    return vendor_errors + verify_pins() + outdated_pins(latest_of) + verify_snapshots()


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("command", choices=("check", "refresh", "outdated", "bump"))
    parser.add_argument("--dry-run", action="store_true", help="bump: propose changes only")
    args = parser.parse_args(argv)
    command = args.command
    if command == "check":
        errors = verify_pins() + verify_snapshots()
    elif command == "refresh":
        errors = refresh_registry()
    elif command == "outdated":
        errors = outdated_pins(latest_version)
    else:
        errors = bump(latest_version, peel_to_commit, dry_run=args.dry_run)
    if errors:
        for error in errors:
            print(error)
        return 1
    buildkit_version = buildkit_pin.pin_version(load_buildkit_pin())
    if command == "check":
        sites = sum(len(extract_pins(path)) for path in discover_sources())
        print(
            f"pins verified against registry: {sites} sites, {len(load_registry())} dependencies, "
            f"buildkit {buildkit_version}"
        )
    elif command == "refresh":
        print(f"registry verified upstream: {len(load_registry())} dependencies, buildkit {buildkit_version}")
    elif command == "outdated":
        print(f"all pins current: {len(load_registry())} dependencies, buildkit {buildkit_version}")
    else:
        state = "would be current" if args.dry_run else "current"
        print(f"pins {state} after bump: {len(load_registry())} dependencies")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
