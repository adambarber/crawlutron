"""Move each `milestone:` label onto the milestone field, then delete the labels.

A dry run is the default. `--apply` writes the fields, re-reads the issue corpus, and
deletes a label only once nothing carries it, so the label is never the lost record.
"""

from __future__ import annotations

import argparse
from collections import Counter
from collections.abc import Mapping, Sequence

from scripts.labels import (
    Runner,
    gh_call,
    gh_payload,
    guarded,
    issue_pages,
    label_names,
    repo_labels,
    run_gh,
)
from scripts.labels_manifest import Refusal, load_config, milestone_prefix

#: (number, title): one repository milestone.
Milestone = tuple[int, str]
#: (label, milestone number, how the two matched): one settled mapping row.
Match = tuple[str, int, str]
#: (issue number, target milestone, the milestone field it has, the labels it carries).
Row = tuple[int, int, int | None, frozenset[str]]
#: (issue number, the milestone labels it carries, its field): one carrier.
Carrier = tuple[int, frozenset[str], int | None]


def _normalize(text: str) -> str:
    """Case-folded, single-spaced text, so a label and a title compare as words."""
    return " ".join(text.split()).lower()


def _follows(title: str, stem: str) -> bool:
    """True when ``title`` is ``stem`` or continues it at a word boundary."""
    if not stem or not title.startswith(stem):
        return False
    return title[len(stem) :][:1] in ("", ":", " ", ",")


def resolve(label: str, prefix: str, titles: Sequence[Milestone]) -> tuple[Match | None, tuple[int, ...]]:
    """(match, candidate numbers) for one label; a guess is reported, never applied."""
    stem = _normalize(label.removeprefix(prefix))
    exact = tuple(number for number, title in titles if _normalize(title) == stem)
    if len(exact) == 1:
        return ((label, exact[0], "title"), ())
    loose = tuple(number for number, title in titles if _follows(_normalize(title), stem))
    if not exact and len(loose) == 1:
        return ((label, loose[0], "prefix"), ())
    return (None, exact or loose or tuple(number for number, _title in titles))


def fetch_milestones(runner: Runner) -> tuple[Milestone, ...]:
    """Every open milestone, refusing a payload that is not a page list."""
    argv = ["api", "--paginate", "--slurp", "repos/{owner}/{repo}/milestones?state=open&per_page=100"]
    pages = gh_payload(runner, argv)
    if not isinstance(pages, list):
        raise Refusal("the milestone listing is not a page list; no mapping can be trusted")
    titles: list[Milestone] = []
    for page in pages:
        if not isinstance(page, list):
            raise Refusal("a milestone page is not a list")
        for entry in page:
            if not isinstance(entry, dict) or not isinstance(entry.get("number"), int):
                raise Refusal("a milestone entry is not an object with a number")
            titles.append((entry["number"], str(entry.get("title") or "")))
    return tuple(titles)


def field_of(entry: Mapping[str, object]) -> int | None:
    """The milestone field's number, or None when the field is empty."""
    field = entry.get("milestone")
    if not isinstance(field, dict):
        return None
    number = field.get("number")
    return number if isinstance(number, int) and not isinstance(number, bool) else None


def carriers(runner: Runner, prefix: str) -> tuple[Carrier, ...]:
    """Every issue carrying a milestone label; pull requests excluded.

    Fieldless reads are included - they are the rows the migration exists for.
    """
    found: list[Carrier] = []
    for page in issue_pages(runner):
        if not isinstance(page, list):
            raise Refusal("an issue page is not a list")
        for entry in page:
            if not isinstance(entry, dict):
                raise Refusal("an issue entry is not an object")
            number = entry.get("number")
            if "pull_request" in entry or not isinstance(number, int):
                continue
            carried = frozenset(name for name in label_names(entry.get("labels")) if name.startswith(prefix))
            if carried:
                found.append((number, carried, field_of(entry)))
    return tuple(found)


def mapping(
    labels: Sequence[str], prefix: str, titles: Sequence[Milestone]
) -> tuple[tuple[Match, ...], tuple[str, ...]]:
    """Every label's milestone, plus one note per label no single title settles."""
    matches: list[Match] = []
    problems: list[str] = []
    for label in sorted(labels):
        match, candidates = resolve(label, prefix, titles)
        if match is None:
            listed = ", ".join(f"#{number}" for number in candidates) or "no candidate"
            problems.append(f"{label!r} matches no single milestone ({listed})")
            continue
        matches.append(match)
    return tuple(matches), tuple(problems)


def rows(corpus: Sequence[Carrier], mapped: Mapping[str, int]) -> tuple[Row, ...]:
    """Each carrier's plan row, refusing one issue whose labels name two milestones."""
    plan: list[Row] = []
    for number, carried, current in corpus:
        targets = {mapped[name] for name in carried if name in mapped}
        if len(targets) != 1:
            raise Refusal(f"#{number} carries {sorted(carried)}, which names {len(targets)} milestones")
        plan.append((number, targets.pop(), current, carried))
    return tuple(plan)


def counts(corpus: Sequence[Carrier]) -> dict[str, int]:
    """How many issues still carry each milestone label."""
    tally: Counter[str] = Counter()
    for _number, carried, _current in corpus:
        tally.update(carried)
    return dict(tally)


def _set_field(runner: Runner, number: int, milestone: int) -> None:
    """Point one issue's milestone field at ``milestone``."""
    argv = ["api", "-X", "PATCH", f"repos/{{owner}}/{{repo}}/issues/{number}", "-F", f"milestone={milestone}"]
    gh_call(runner, argv)


def _migrate_issue(
    runner: Runner, number: int, milestone: int, current: int | None, carried: frozenset[str]
) -> None:
    """Set the field first when it is empty, then drop the labels: the record is never lost."""
    if current is None:
        _set_field(runner, number, milestone)
    gh_call(runner, ["issue", "edit", str(number), "--remove-label", ",".join(sorted(carried))])


def delete_labels(runner: Runner, labels: Sequence[str], left: Mapping[str, int]) -> None:
    """Delete each migrated label, refusing while any issue still carries one."""
    blocked = {name: count for name, count in sorted(left.items()) if count}
    if blocked:
        raise Refusal(f"the migration is incomplete, carriers remain: {blocked}")
    for name in labels:
        gh_call(runner, ["label", "delete", name, "--yes"])


def _report(matches: Sequence[Match], problems: Sequence[str], titles: Mapping[int, str]) -> None:
    """Print the settled mapping and every label the plan could not settle."""
    for label, number, how in matches:
        print(f"map: {label} -> #{number} {titles[number]} ({how})")
    for problem in problems:
        print(f"unmatched: {problem}")


def _print_plan(plan: Sequence[Row], titles: Mapping[int, str]) -> tuple[int, int]:
    """Print each row, refusing a field that contradicts its label; return (to set, fielded)."""
    to_set = 0
    fielded = 0
    for number, target, current, _carried in plan:
        if current is None:
            to_set += 1
            print(f"#{number} +milestone #{target} {titles[target]}")
        elif current == target:
            fielded += 1
        else:
            raise Refusal(
                f"#{number} names field #{current} but its label names #{target}; refusing to guess"
            )
    return to_set, fielded


def migrate(*, apply: bool, runner: Runner) -> int:
    """Plan the migration, write the fields on `--apply`, then delete the emptied labels."""
    config = load_config()
    prefix = milestone_prefix(config)
    live = sorted(name for name in repo_labels(runner) if name.startswith(prefix))
    if not live:
        print("migration: no milestone labels live; nothing to migrate")
        return 0
    titles = fetch_milestones(runner)
    by_number = dict(titles)
    matches, problems = mapping(live, prefix, titles)
    _report(matches, problems, by_number)
    if problems:
        raise Refusal(f"{len(problems)} milestone label(s) name no milestone; map them by hand")
    mapped = {label: number for label, number, _how in matches}
    plan = rows(carriers(runner, prefix), mapped)
    to_set, fielded = _print_plan(plan, by_number)
    if not apply:
        print(f"migration: {len(plan)} issues; {to_set} to set; {fielded} already fielded; dry run")
        return 0
    for number, target, current, carried in plan:
        _migrate_issue(runner, number, target, current, carried)
    left = counts(carriers(runner, prefix))
    delete_labels(runner, live, left)
    print(
        f"migration: {to_set} fields written; {len(live)} labels deleted; {sum(left.values())} carriers left"
    )
    return 0


def _parse_args(argv: Sequence[str] | None) -> argparse.Namespace:
    """The dry run is the default; `--apply` is the only writing mode."""
    parser = argparse.ArgumentParser(
        prog="labels_milestones", description="Migrate milestone labels onto the milestone field."
    )
    parser.add_argument("--apply", action="store_true", help="write the fields, then delete the labels")
    parser.add_argument("--dry-run", action="store_true", help="print the plan and write nothing (default)")
    args = parser.parse_args(argv)
    if args.apply and args.dry_run:
        parser.error("--apply and --dry-run are mutually exclusive")
    return args


def main(argv: Sequence[str] | None = None, runner: Runner | None = None) -> int:
    """The dry run is the default; `--apply` writes each field before it deletes a label."""
    args = _parse_args(argv)
    return guarded(lambda: migrate(apply=args.apply, runner=runner or run_gh))


if __name__ == "__main__":
    raise SystemExit(main())
