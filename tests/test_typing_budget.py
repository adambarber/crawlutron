"""The annotation ratchet: every declared record and every ``Any`` in an annotation or a type alias is
counted; each budget literal is the measured live count, and both move down to zero in the commit
that removes rows. An ``Any`` is a claim nobody checks; a record is a key set nobody declares.
"""

from __future__ import annotations

import ast
from collections.abc import Callable, Iterator
from pathlib import Path

import pytest

from tests._ratchet import (
    _read,
    budget_is_tight,
    budget_not_exceeded,
    collection_is_declared,
    collector_sees_the_whole_tree,
    walk,
)
from tests._ratchet import (
    definition_counts as walked_definitions,
)
from tests._ratchet import (
    report as ratchet_report,
)
from tests._typing_classifier import ANY as _ANY
from tests._typing_classifier import METRIC as _METRIC
from tests._typing_classifier import Offender, candidates
from tests._walk_primitives import discovered_files, get_test_roots, import_roots, read_file_text
from tests.chokepoint_paths import ADMISSION_ROOT, APP_ROOT, MCP_ROOT, REPO_ROOT
from tests.chokepoint_walks import trees_under


def offenders(metric: str) -> list[Offender]:
    """The work list for `metric`, in tree order.

    Tree order because every entry is a position to edit, and a reader works
    down the list module by module rather than by how bad it is.
    """
    found: list[Offender] = []
    for candidate, where, detail in walk(candidates):
        if candidate == metric:
            found.append(Offender(where, detail))
    return found


def measurement(metric: str) -> int:
    """The number `metric` is compared against."""
    return len(offenders(metric))


def scripts_candidates(tree: ast.AST) -> list[tuple[str, int, str]]:
    """Every candidate a scripts module offers, reusing the shared record detector."""
    return candidates(tree)


def _walk(roots: tuple[Path, ...]) -> Iterator[tuple[str, str, str]]:
    """Every root through the shared record classifier, labeled by module."""
    for root in roots:
        for path, tree in trees_under(root):
            relative = path.relative_to(REPO_ROOT).as_posix()
            for candidate, line, source in candidates(tree):
                yield candidate, f"{relative}:{line}", source


def _offenders(walk, metric: str) -> list[Offender]:
    """The work list a root's walk offers, in tree order."""
    return [Offender(where, detail) for candidate, where, detail in walk if candidate == metric]


def _gate(*roots: Path) -> tuple[Callable[[str], list[Offender]], Callable[[str], int]]:
    """The (offenders, measurement) pair a typing gate over ``roots`` reads."""

    def work(metric: str) -> list[Offender]:
        return _offenders(_walk(roots), metric)

    def measure(metric: str) -> int:
        return len(work(metric))

    return work, measure


scripts_offenders, _scripts_measurement = _gate(REPO_ROOT / "scripts")


def report() -> None:
    def headline(metric: str, shown: int, budget: int) -> str:
        return f"{metric:<18} {shown:>4} / budget {budget:<4} [{'OVER' if shown > budget else 'ok'}]"

    ratchet_report({}, _read((measurement, offenders)), headline=headline)


_SCRIPTS_SEALED = (
    "undeclared record: the scripts tree is sealed at zero (#389) -- declare the "
    "record (a TypedDict or the model it mirrors) or name the "
    "system type it honestly is: "
)


def test_zero_undeclared_records_in_scripts() -> None:
    """scripts/ is sealed at zero: no budget row survives (#389).

    The classifier is the chokepoint -- an undeclared record or an ``Any`` is a
    hard failure that names its file and line; no sanction surface survives.
    """
    found = scripts_offenders(_METRIC) + scripts_offenders(_ANY)
    assert not found, _SCRIPTS_SEALED + "; ".join(str(o) for o in found)
    _assert_undeclared_record_fires()


def _assert_undeclared_record_fires() -> None:
    """The classifier fires on an undeclared record and not on a declared one."""
    defective = ast.parse("def load() -> dict[str, Any]: ...")
    assert _METRIC in {metric for metric, _line, _source in candidates(defective)}
    clean = ast.parse("def load() -> dict[str, str]: ...")
    assert not list(candidates(clean))


def test_the_scripts_typing_budget_reaches_scripts() -> None:
    """The H1 reach, kept as the sealed gate's bite proof: the shared classifier
    fires on a synthetic undeclared record, so one introduced into scripts/ fails
    the sealed zero assertion above with its file and line named.
    """
    _assert_undeclared_record_fires()


#: Tests budget: the 10 record rows live under packages/<member>/tests homes a flat walk never saw
#: (#2222), two of them alias spellings, and the 9 annotated Any rows are the open program.
_TEST_BUDGETS = {_METRIC: 10, _ANY: 9}

_SUITE_HOMES = tuple(REPO_ROOT / home for home in get_test_roots())

#: Production homes: the manifest's own import roots, so a new member is walked without an edit.
_PRODUCTION_HOMES = tuple(REPO_ROOT / relative for relative in import_roots())

suite_offenders, suite_measurement = _gate(*_SUITE_HOMES)

#: Production: every member import root, derived from the uv manifest rather than a hand list,
#: so a new member is walked without an edit here. Both metrics move down only.
_PRODUCTION_BUDGETS = {_METRIC: 70, _ANY: 14}

#: Per-root Any literals: a growth inside one root names that root (a clean root goes red on its
#: own seal at 0), instead of hiding in a raised aggregate. Each removal lowers its literal.
_PRODUCTION_ANY_BY_ROOT = {
    "apps/cli/src/crawlutron_cli": 0,
    "apps/mcp/src/crawlutron_mcp_app": 0,
    "apps/service/src/crawlutron_service": 0,
    "packages/core/src/crawlutron": 2,
    "packages/crawlutron-admit/src/crawlutron_admit": 10,
    "packages/extract/src/crawlutron_extract": 0,
    "packages/mcp/src/crawlutron_mcp": 2,
    "packages/rest/src/crawlutron_rest": 0,
    "packages/safe-url/src/safe_url": 0,
    "packages/sdk/src/crawlutron_sdk": 0,
}

production_offenders, production_measurement = _gate(*_PRODUCTION_HOMES)


_TESTS_REMEDY = (
    "tests/ annotations: declare the record's key set (a test-local TypedDict or the "
    "production model it mirrors), or replace `Any` with the type the value actually has. "
    "Each declaration lowers the matching budget in `_TEST_BUDGETS` in the same commit."
)

_PRODUCTION_REMEDY = (
    "production typing: name the type the value actually has -- the model it mirrors, a "
    "TypedDict for a closed key set, or `object` where the value is genuinely opaque. "
    "Each removal lowers `_PRODUCTION_BUDGETS` in the same commit."
)


test_tests_budget_is_not_exceeded = budget_not_exceeded(
    _TEST_BUDGETS,
    _read((suite_measurement, suite_offenders)),
    subject="tests typing",
    remedy=_TESTS_REMEDY,
)
test_tests_budget_is_tight = budget_is_tight(
    _TEST_BUDGETS, _read((suite_measurement, suite_offenders)), subject="tests typing"
)
test_tests_collection_is_declared = collection_is_declared(_TEST_BUDGETS, subject="tests typing")

test_production_budget_is_not_exceeded = budget_not_exceeded(
    _PRODUCTION_BUDGETS,
    _read((production_measurement, production_offenders)),
    subject="production typing",
    remedy=_PRODUCTION_REMEDY,
)
test_production_budget_is_tight = budget_is_tight(
    _PRODUCTION_BUDGETS,
    _read((production_measurement, production_offenders)),
    subject="production typing",
)
test_production_collection_is_declared = collection_is_declared(
    _PRODUCTION_BUDGETS, subject="production typing"
)


def _fresh_walk(*roots: Path) -> Iterator[tuple[str, str, str]]:
    """The same sweep over freshly parsed files, independent of the shared AST cache."""
    for root in roots:
        for path in discovered_files(root, "*.py"):
            tree = ast.parse(read_file_text(path), filename=str(path))
            relative = path.relative_to(REPO_ROOT).as_posix()
            yield from (
                (candidate, f"{relative}:{line}", source) for candidate, line, source in candidates(tree)
            )


def test_a_fresh_parse_counts_the_same_records_as_the_shared_walk() -> None:
    """Two enumerations, one count: the cached canonical walk and a fresh parse of the
    same tracked files must agree, or one of them is not reading the test homes at all.
    """
    for metric in (_METRIC, _ANY):
        fresh = _offenders(_fresh_walk(*_SUITE_HOMES), metric)
        assert suite_measurement(metric) == len(fresh), (
            f"{metric}: the shared walk says {suite_measurement(metric)} and a fresh parse "
            f"says {len(fresh)}: " + "; ".join(str(item) for item in fresh[:5])
        )


def _code_reached(*roots: Path) -> int:
    """Functions and classes the shared walk reaches under these roots. Reach is proved
    against walked code, never the offender count: at the terminus that count is ZERO, so a
    walk that saw nothing would lie about the same number a clean tree does.
    """
    return sum(
        1
        for root in roots
        for _path, tree in trees_under(root)
        for node in ast.walk(tree)
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef))
    )


def test_the_tests_gate_walks_every_declared_test_home() -> None:
    """The gate's homes are the door's homes, and a flat walk reaches strictly less code
    (#2222): a member's own test home is never reached by a walk of the flat ``tests/``.
    """
    member_homes = tuple(REPO_ROOT / home for home in get_test_roots() if home != "tests")
    assert member_homes, "the door declares no member test home, so the widening is unreachable"
    assert _code_reached(*member_homes) > 0, "no code under a member test home: the walk is flat"
    assert _code_reached(*_SUITE_HOMES) > _code_reached(REPO_ROOT / "tests"), (
        "the widened walk reaches no more code than the flat tests/ dir: the homes are not walked"
    )


def test_the_declared_gate_refuses_an_empty_budget_table() -> None:
    """An empty table iterates nothing, so the gate would be satisfied by silence."""
    empty = collection_is_declared({}, subject="tests typing")
    with pytest.raises(AssertionError, match="hollow"):
        empty()


def _listed(metric: str) -> list[object]:
    """One walked row for the record metric, so a drift probe has something to count."""
    return ["an undeclared record"] if metric == _METRIC else []


def test_a_measurement_equal_to_its_walk_under_a_stale_budget_reds() -> None:
    """The #1942 falsifier, carried by tightness: a measurement defined as its own
    walk count is still not the declared literal, so a budget above it is stale.
    """

    def measure(metric: str) -> int:
        return len(_listed(metric))

    gate = budget_is_tight({_METRIC: 5}, (measure, _listed), subject="probe")
    with pytest.raises(AssertionError, match="the budget of 5 is stale"):
        gate(_METRIC)


def test_a_measurement_over_its_budget_reds_naming_the_metric() -> None:
    """A drift past the budget reds, naming the metric."""

    def drifted(metric: str) -> int:
        return 300

    gate = budget_not_exceeded({_METRIC: 1}, (drifted, _listed), subject="probe", remedy="fix")
    with pytest.raises(AssertionError, match=f"{_METRIC}: 300 exceeds the budget of 1"):
        gate(_METRIC)


def test_the_tests_typing_budget_reaches_tests() -> None:
    """The H1 reach: the walk names real Any rows under the declared test homes, and real
    record rows under a member's own home. Mutant: a gate pointed at a root holding no code.
    """
    homes = tuple(f"{home}/" for home in get_test_roots())
    found = suite_offenders(_ANY)
    assert found, "a gate that walks nothing also measures zero"
    stray = [offender for offender in found if not offender.where.startswith(homes)]
    assert not stray, f"an Any row outside every declared test home: {stray[:3]}"
    member_rows = [
        offender
        for offender in suite_offenders(_METRIC)
        for home in homes
        if home != "tests/"
        if offender.where.startswith(home)
    ]
    assert member_rows, (
        "no record row under a packages/<member>/tests home: the walk is reading flat tests/ only"
    )
    _assert_undeclared_record_fires()


def test_the_production_gate_sees_the_roots_app_root_alone_hides() -> None:
    """The gate-scope defect (#2222): APP_ROOT alone cannot see admit's or mcp's Any
    rows. Mutant: `_gate(APP_ROOT)` reds the differential and both root-naming asserts.
    """
    named = {offender.where.split(":", 1)[0] for offender in production_offenders(_ANY)}
    for root in (ADMISSION_ROOT, MCP_ROOT):
        prefix = root.relative_to(REPO_ROOT).as_posix() + "/"
        assert any(item.startswith(prefix) for item in named), (
            f"no Any row under {prefix}: the walk is not reading that member root"
        )
    _, core_measure = _gate(APP_ROOT)
    assert production_measurement(_ANY) > core_measure(_ANY), (
        "the member-root walk must exceed APP_ROOT alone, or the widening did nothing"
    )
    assert _code_reached(*_PRODUCTION_HOMES) > _code_reached(APP_ROOT), (
        "the widened walk reaches no more code than APP_ROOT alone: a member root is missed"
    )


def test_every_member_root_has_its_own_any_literal() -> None:
    """Each member root's Any is pinned by root, so a new member or a growth inside one
    names itself; a root pinned at 0 stays sealed. Mutant: a planted Any in a clean root
    while the aggregate literal rises -- the aggregate stays green, this row does not.
    """
    derived = {root.relative_to(REPO_ROOT).as_posix() for root in _PRODUCTION_HOMES}
    assert set(_PRODUCTION_ANY_BY_ROOT) == derived, (
        "the per-root table and the manifest disagree: "
        f"missing {sorted(derived - set(_PRODUCTION_ANY_BY_ROOT))}, "
        f"stale {sorted(set(_PRODUCTION_ANY_BY_ROOT) - derived)}"
    )
    for relative, budget in sorted(_PRODUCTION_ANY_BY_ROOT.items()):
        _, measure = _gate(REPO_ROOT / relative)
        assert measure(_ANY) == budget, (
            f"{relative}: {measure(_ANY)} annotated Any, pinned at {budget}; give the value a "
            "concrete type or move this literal in the commit that earns it"
        )


def _walked() -> dict[str, int]:
    return walked_definitions()


# The walk's reach floor drops with the tree's declared records; the floor is
# a reach proof (walked must EXCEED it), not the ratchet itself.
test_collector_sees_the_whole_tree = collector_sees_the_whole_tree(
    _walked, {"function": 1000, "class": 200}, subject="typing"
)


def test_the_collector_counts_any_including_a_callables_spine() -> None:
    """#2222: a spine Any is the same unverified claim as a bare one, so both count.
    Mutant: the bare-only check (`annotation.id == "Any"`) misses the spine row.
    """
    bare = ast.parse("def f(profile: Any) -> Any: ...")
    counted = {metric for metric, _line, _source in candidates(bare)}
    assert counted == {_ANY}, f"a bare Any must be its own counted defect: {counted}"

    spine = ast.parse("def g(fn: Callable[[Any, set[int]], Any]) -> None: ...")
    assert {metric for metric, _line, _source in candidates(spine)} == {_ANY}, (
        "the Any inside a Callable's spine counts too"
    )

    qualified = ast.parse("def g(v: typing.Any) -> None: ...")
    assert {metric for metric, _line, _source in candidates(qualified)} == {_ANY}, "typing.Any counts"

    other_namespace = ast.parse("def f(v: SomeModule.Any) -> None: ...\nHint = enum.Any")
    assert list(candidates(other_namespace)) == [], (
        "an attribute spelled Any in another namespace is that namespace's type, not typing.Any"
    )


def test_the_collector_counts_the_alias_spellings_and_refuses_display_values() -> None:
    """#2222: an alias declares a type, so its Any and its record both count -- through the
    PEP 695 spelling, the pre-695 `TypeAlias`, and a multi-target assignment.
    Mutant: gating the Assign arm on `_alias_value_mentions_any` alone drops the record.
    """
    aliases = ast.parse("type Body = dict[str, Any]\nRoute = Any\n")
    assert {metric for metric, _line, _source in candidates(aliases)} == {_ANY, _METRIC}, (
        "an Any in a type alias is the same claim as one in an annotation; `Body` is also a record"
    )
    only_any = ast.parse("Route = Any")
    assert {metric for metric, _line, _source in candidates(only_any)} == {_ANY}, (
        "an alias to bare Any is an Any claim, and no record"
    )
    bare_record = ast.parse("type Rows = dict")
    assert {metric for metric, _line, _source in candidates(bare_record)} == {_METRIC}, (
        "an alias to a bare record is an undeclared record even with no Any inside it"
    )
    legacy = ast.parse("from typing import TypeAlias\nBody: TypeAlias = dict[str, Any]")
    assert {metric for metric, _line, _source in candidates(legacy)} == {_ANY, _METRIC}, (
        "the pre-695 `X: TypeAlias = ...` declares the same type a caller is checked against"
    )
    multi = ast.parse("Left = Right = dict[str, Any]")
    assert {metric for metric, _line, _source in candidates(multi)} == {_ANY, _METRIC}, (
        "a multi-target alias assigns one type to two names, and both are checked against it"
    )
    annotated = ast.parse("JobRef = Annotated[dict[str, Any], Field(strict=True)]")
    assert {metric for metric, _line, _source in candidates(annotated)} == {_ANY, _METRIC}, (
        "a call inside the alias metadata must not hide the Any it wraps"
    )
    computed = ast.parse("this = cast(Any, self).value")
    assert list(candidates(computed)) == [], "a computed value is not a type alias"
    display = ast.parse('DEFAULTS = {"retries": typing.Any}')
    assert list(candidates(display)) == [], "a dict display is a value binding, not a type alias"


def test_the_collector_reads_a_quoted_or_qualified_record_by_its_type() -> None:
    """#2222: quoting or qualifying an annotation cannot retire it -- a quoted type is
    parsed before the predicates see it, and `typing.Dict` is the same record as `Dict`.
    Mutant: skipping `Constant` annotations drops the quoted row.
    """
    quoted = ast.parse('def f(spec: "dict[str, Any]") -> "int": ...')
    assert {metric for metric, _line, _source in candidates(quoted)} == {_ANY, _METRIC}, (
        "a quoted annotation is a type too, so the ban cannot be escaped by quoting it"
    )
    qualified_record = ast.parse("def f(v: typing.Dict) -> None: ...")
    assert {metric for metric, _line, _source in candidates(qualified_record)} == {_METRIC}, (
        "the spelling must not decide: typing.Dict is the same undeclared record as Dict"
    )
    metadata_record = ast.parse("def f(v: Annotated[dict, Field(description='body')]) -> None: ...")
    assert {metric for metric, _line, _source in candidates(metadata_record)} == {_METRIC}, (
        "the record under Annotated is still the type a caller is checked against"
    )
    foreign_record = ast.parse("def f(v: mylib.Dict[str, str]) -> None: ...")
    assert list(candidates(foreign_record)) == [], (
        "a qualified record root in another namespace is not typing.Dict"
    )
    declared = ast.parse("def h(profile: dict[str, str]) -> None: ...\ntype Clean = dict[str, str]")
    assert list(candidates(declared)) == [], "a declared position is not an exit"


def test_the_collector_classifies_records_the_way_the_remedy_assumes() -> None:
    """A bite proof for a corpus detector: other gates plant a synthetic name, but a
    whole-tree walker cannot, so its input is its own proof -- including the open-
    payload case that must NOT be flagged (defect and ``JsonValue`` share a spelling).
    """
    parsed = ast.parse(
        "\n".join(
            [
                "def declared(view: JobStatusView) -> JobStatusView: ...",
                "def open_payload(body: JsonValue) -> JsonValue: ...",
                "def header_map(headers: dict[str, str]) -> None: ...",
                "def stats_bag(stats: dict[str, int]) -> None: ...[0]",
                "def concrete(url: str, port: int) -> None: ...",
                "def hook(fn: Callable[[int, set[int]], int]) -> None: ...[0]",
            ]
        ).replace("[0]", "")
    )
    measured = {source for _metric, _line, source in candidates(parsed)}
    assert measured == set(), f"collector flagged annotations that declare or are honest: {sorted(measured)}"

    # A `JsonValue` ALIASED as a dict is a declared record. This is the shape the remedy asks for, and the
    # collector must not keep counting it forever.
    aliased = ast.parse(
        "def view(v: dict[str, JsonValue]) -> None: ...\ndef w(v: dict[str, str]) -> None: ..."
    )
    assert list(candidates(aliased)) == [], "an annotation with a system type in it is not an exit"

    # The defect, in both of the forms the tree actually has it.
    defective = ast.parse(
        "def a(v: dict[str, Any]) -> None: ...\ndef b(v: list[dict[str, Any]] | None) -> None: ..."
    )
    assert {line for _metric, line, _source in candidates(defective)} == {1, 2}, "an exit must be counted"

    # A bare container declares nothing at all, and needs no `Any` to admit it.
    assert list(candidates(ast.parse("def a(v: dict) -> None: ..."))), "a bare dict is the purest case"

    # A callable's own arguments are not a RECORD -- but an Any in its spine is still
    # an Any (#2222), so the metric is the Any and never a record.
    callable_only = ast.parse("def a(fn: Callable[[Any, set[int]], Any]) -> None: ...")
    assert {metric for metric, _line, _source in candidates(callable_only)} == {_ANY}, (
        "every name inside the annotation is not a record, but its Any still counts"
    )


def test_the_status_view_is_a_declared_record() -> None:
    """The record this gate was written for, at its own definition: relaxing it back
    to a bare record would leave the budget unchanged, re-absorbing the declared key
    set -- so the declaration itself is a tested fact, not an assumption.
    """
    from crawlutron.storage.job_store import JobStatusView

    assert issubclass(JobStatusView, dict), "a TypedDict is a dict at runtime, so this is the weak half"
    assert getattr(JobStatusView, "__required_keys__", None), "every key of the view must be mandatory"
    annotations = JobStatusView.__annotations__
    assert "kind" in annotations, "the key the defect dropped"
    assert "cap_truncated" in annotations, "the key a pydantic default was hiding behind"
    assert all(key in annotations for key in ("job_id", "status", "stats", "error"))
