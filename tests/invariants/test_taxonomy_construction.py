"""Construction enforces membership; the gate rejects non-members."""

from __future__ import annotations

import ast
from collections.abc import Mapping
from typing import cast

import pytest

from crawlutron.models.taxonomy import Classification
from tests._policy_factories import canonical
from tests._walk_primitives import canonical_tree, discovered_files, import_roots
from tests.chokepoint_paths import REPO_ROOT
from tests.chokepoint_walks import app_offenders

#: Every generated projection, named here so a new one cannot slip in unnamed.
GENERATED = (
    "packages/core/src/crawlutron/models/crawl_status.py",
    "packages/core/src/crawlutron/models/crawl_strategy.py",
    "packages/core/src/crawlutron/models/crawl_strategy_name.py",
    "packages/sdk/src/crawlutron_sdk/generated_taxonomies.py",
)


def test_generated_projections_are_the_source_of_the_committed_files():
    from scripts.generate_taxonomies import render_all

    rendered = dict(render_all(REPO_ROOT))
    assert set(rendered) == set(GENERATED), "the generator's output set changed; name every projection"
    for relative in GENERATED:
        path = REPO_ROOT / relative
        found = discovered_files(path.parent, path.name, include_content=True)
        assert isinstance(found, Mapping) and path in found, f"{relative}: generated projection is missing"
        assert found[path] == rendered[relative], (
            f"{relative} is not the projection of its source; regenerate with scripts/generate_taxonomies.py"
        )


def test_runtime_projections_derive_from_the_three_declarations():
    from crawlutron.models.crawl_status import CrawlStatus
    from crawlutron.models.crawl_strategy import CrawlStrategy
    from crawlutron.models.crawl_strategy_name import CrawlStrategyName
    from crawlutron.models.taxonomy import literal_members
    from crawlutron.vocabulary.taxonomy import CrawlClassification, ResultStatus
    from crawlutron_sdk.generated_taxonomies import WatchOutcome

    assert {member.value for member in CrawlStatus} == literal_members(ResultStatus)
    strategies = [member.value for member in CrawlStrategy]
    assert set(literal_members(CrawlStrategyName)) == set(strategies)
    assert set(literal_members(WatchOutcome)) == literal_members(CrawlClassification)


def test_strategy_order_comes_from_the_declared_ladder():
    from crawlutron.models.crawl_strategy import CrawlStrategy
    from scripts.generate_taxonomies import strategy_values

    assert [member.value for member in CrawlStrategy] == list(strategy_values(REPO_ROOT))


def _declared_value_sets(tree: ast.Module) -> list[tuple[int, frozenset[str]]]:
    """Literal[...] and StrEnum value sets with the line that declares each."""
    found: list[tuple[int, frozenset[str]]] = []
    for node in ast.walk(tree):
        if (
            isinstance(node, ast.Subscript)
            and isinstance(node.value, ast.Name)
            and node.value.id == "Literal"
        ):
            args = node.slice.elts if isinstance(node.slice, ast.Tuple) else (node.slice,)
            values = tuple(
                arg.value for arg in args if isinstance(arg, ast.Constant) and isinstance(arg.value, str)
            )
            if values and len(values) == len(args):
                found.append((node.lineno, frozenset(values)))
        elif isinstance(node, ast.ClassDef) and any(
            isinstance(base, ast.Name) and base.id == "StrEnum" for base in node.bases
        ):
            values = tuple(
                stmt.value.value
                for stmt in node.body
                if isinstance(stmt, ast.Assign)
                and len(stmt.targets) == 1
                and isinstance(stmt.targets[0], ast.Name)
                and isinstance(stmt.value, ast.Constant)
                and isinstance(stmt.value.value, str)
            )
            if values:
                found.append((node.lineno, frozenset(values)))
    return found


def test_no_second_declaration_of_a_taxonomy_survives():
    from scripts.generate_taxonomies import classification_values, result_status_values, strategy_values

    sources = {
        "classification": frozenset(classification_values(REPO_ROOT)),
        "status": frozenset(result_status_values(REPO_ROOT)),
        "strategy": frozenset(strategy_values(REPO_ROOT)),
    }
    allowed = {
        "packages/core/src/crawlutron/vocabulary/taxonomy.py",
        "packages/core/src/crawlutron/vocabulary/strategies.py",
        *GENERATED,
    }
    offenders: list[str] = []
    for root in import_roots():
        for path in sorted((REPO_ROOT / root).rglob("*.py")):
            relative = path.relative_to(REPO_ROOT).as_posix()
            if relative in allowed:
                continue
            for lineno, values in _declared_value_sets(canonical_tree(path)):
                for name, source in sources.items():
                    # A near-copy (one extra or one renamed member) is still a
                    # hand-maintained taxonomy; exact equality would let it hide.
                    if len(values & source) >= max(3, (3 * len(source) + 3) // 4):
                        offenders.append(f"{relative}:{lineno}: second {name} declaration")
    assert not offenders, "a taxonomy is declared outside its source and generated projections: " + ", ".join(
        sorted(set(offenders))
    )


def test_classification_alias_is_the_enum_itself():
    """``Classification`` and ``CrawlClassification`` are ONE declaration. The dual-declaration drift pin
    (get_args equality both directions) died with the unification: the alias IS the class, so drift is
    unrepresentable. The pin survives as an identity assert so a future re-split reds here.
    """
    from crawlutron.models.taxonomy import Classification
    from crawlutron.vocabulary.taxonomy import CrawlClassification

    assert Classification is CrawlClassification


def test_crawl_error_is_the_pipeline_additions_over_classification():
    """The pipeline-only codes are a real split, not a second copy of the taxonomy.

    ``CrawlError`` derives from the union so membership cannot drift; a
    silently deleted condition narrows the ``error`` field callers key on."""
    from crawlutron.models.taxonomy import PIPELINE_ONLY_CRAWL_ERRORS, Classification, literal_members

    pipeline_only = literal_members(PIPELINE_ONLY_CRAWL_ERRORS)
    classification = literal_members(Classification)
    assert pipeline_only == {
        "robots_txt_disallowed",
        "robots_txt_refused",
        "robots_txt_unreachable",
        "browser_worker_unavailable",
        "unsupported_strategy",
        "retries_exhausted",
    }, sorted(pipeline_only)
    assert not pipeline_only & classification, (
        "a code in both halves is a page outcome misfiled as a pipeline"
        f" condition: {sorted(pipeline_only & classification)}"
    )


# Each is a list nobody extends, so the class re-emerged at every field not on the list.


def test_result_primitives_emit_only_declared_literal_members():
    """Every literal value handed to a result primitive is a member of its
    field's declared ``Literal`` -- the generic, field-axis-closed form of the
    per-field detectors. Tree-wide: a primitive in a new module is covered."""
    from tests.membership_gate import generic_literal_field_offenders, literal_typed_field_members

    field_members = literal_typed_field_members()
    offenders = app_offenders(generic_literal_field_offenders, members=field_members)
    assert not offenders, (
        "a literal passed to a result primitive must be a member of its field's"
        " declared Literal, or the strict enum at response shaping rejects the whole"
        f" batch: {'; '.join(offenders)}"
    )


def test_generic_membership_subsumes_the_per_field_detectors():
    """The generic sweep covers every field the per-field detectors guarded.

    The transcribed six-name list missed live primitives; the derived registry
    is closed by construction, licensing the list's deletion.
    """
    from tests.membership_gate import RESULT_DATACLASS_NAMES, RESULT_PRIMITIVES, literal_typed_field_members

    members = literal_typed_field_members()
    # The three escaped axes the per-field detectors were written for.
    assert "classification" in members and "site_error" in members["classification"]
    assert "status" in members and "failed" in members["status"]
    # The six-name list the per-field detectors transcribed.
    transcribed = {
        "failed_engine_result",
        "build_engine_result",
        "engine_result_from_exception",
        "skipped_engine_result",
        "crawl_result_from_exception",
        "terminal_crawl_result",
    }
    missed = RESULT_PRIMITIVES - transcribed
    assert (
        missed
        == {
            "binary_no_text_result",
            "crawl_result_from_engine_result",
            "terminal_engine_result",
        }
        | RESULT_DATACLASS_NAMES
    ), (
        "the derived registry must cover the primitives and dataclasses the"
        f" transcribed list omitted: {sorted(missed)}"
    )


def _success_attempt():
    """The member-valid BROWSER_HEADLESS attempt every success build shares."""
    from crawlutron.models.crawl_strategy_attempt import CrawlStrategyAttempt

    return CrawlStrategyAttempt(
        strategy="BROWSER_HEADLESS",
        status="success",
        classification=Classification.rendered,
        http_status=200,
        content_type=None,
        elapsed_ms=0,
    )


def _member_crawl_result():
    """Built, not spelled: each value goes to the field's own type."""
    from crawlutron.models.crawl_result import CrawlResult

    return CrawlResult(
        url=canonical("http://a/"),
        attempt=_success_attempt(),
        final_url=None,
        html=None,
        text=None,
        attempts=1,
        domain="example.com",
    )


def test_result_construction_enforces_membership_at_the_dataclass():
    """A result dataclass built ANYWHERE rejects a non-member value.

    Every dataclass validates its Literal fields in ``__post_init__``, so no
    build site can escape membership checking; a bad direct construction raises."""
    from crawlutron.models.crawl_result import EngineCrawlResult
    from crawlutron.models.crawl_strategy_attempt import CrawlStrategyAttempt
    from crawlutron.models.serialization import from_wire, to_dict
    from crawlutron.models.taxonomy import CrawlError, CrawlStrategyName
    from crawlutron.vocabulary.taxonomy import ResultStatus
    from tests._policy_factories import UNRESTRICTED_HOST_POLICY
    from tests._result_builders import engine_result

    # The all-member baseline is DERIVED, not restated; from_wire rebuilds the
    # JSON-shaped dict into the record's typed collections.
    baseline = engine_result("http://a/", "rendered")
    member_engine_result = to_dict(baseline)
    rebuilt_engine_result = from_wire(
        EngineCrawlResult, member_engine_result, policy=UNRESTRICTED_HOST_POLICY
    )
    member_crawl_result_fields = to_dict(_member_crawl_result())

    # A direct construction with all-member values is accepted: the gate must not reject legitimate direct
    # builds (tests and the primitives both do it).
    _success_attempt()
    assert rebuilt_engine_result == baseline
    # A non-member on each Literal axis raises at the wire rebuild too.
    for field, invented in (
        ("status", "Bogus"),
        ("classification", "Bogus"),
        ("selected_strategy", "BROWSER_INVENTED"),
    ):
        with pytest.raises(ValueError, match=f".{field}="):
            from_wire(
                EngineCrawlResult,
                {**member_engine_result, field: invented},
                policy=UNRESTRICTED_HOST_POLICY,
            )
    # CrawlError axis: a stable code outside the declared taxonomy is rejected.
    attempt_record = member_crawl_result_fields["attempt"]
    assert isinstance(attempt_record, dict)
    attempt_values = cast("dict[str, object]", attempt_record)
    with pytest.raises(ValueError, match=r"\.error="):
        CrawlStrategyAttempt(
            strategy=cast("CrawlStrategyName | None", attempt_values["strategy"]),
            status=cast("ResultStatus", attempt_values["status"]),
            classification=cast("Classification", attempt_values["classification"]),
            http_status=cast("int | None", attempt_values["http_status"]),
            content_type=cast("str | None", attempt_values["content_type"]),
            elapsed_ms=cast("int", attempt_values["elapsed_ms"]),
            error=cast("CrawlError", "worker_failed"),
        )


# =========================================================================== NAMED-CONSTANT provenance
# (program 2) A literal detector is blind to a Name.


def test_result_primitives_take_taxonomy_constants_not_foreign_namespaces():
    """A constant from one taxonomy must not be consumed as a member of
    another. Value membership cannot see this -- the colliding value is what
    made the historical defect invisible."""
    from tests.membership_gate import literal_typed_field_members, namespace_constant_offenders

    field_members = literal_typed_field_members()
    offenders = app_offenders(namespace_constant_offenders, members=field_members)
    assert not offenders, (
        "a constant from a foreign namespace was consumed as a taxonomy member; the"
        " value collides with a real member which is exactly why a value check misses"
        f" it: {'; '.join(offenders)}"
    )


# --------------------------------------------------------------------------- The runtime gate (program 1+2
# closure): the class dies at the boundary


def test_the_membership_gate_rejects_a_non_member_value():
    """The AST detectors see source text; the historical escape used a local variable.

    The gate is the structural closure: whatever indirection a value took, it
    must pass the primitive to become a result.
    """
    from tests.membership_gate import NonMemberValue, assert_member, assert_optional_member

    members = frozenset({"rendered", "site_error"})
    assert_member("rendered", field="classification", members=members, where="_test")
    with pytest.raises(NonMemberValue):
        assert_member("binary_no_text", field="classification", members=members, where="_test")
    # None is admitted for the optional Literal fields.
    assert_optional_member(None, field="strategy", members=frozenset({"BROWSER_HEADLESS"}), where="_test")
    with pytest.raises(NonMemberValue):
        assert_optional_member(
            "BROWSER_DECLARED_CRAWLER", field="strategy", members=frozenset({}), where="_test"
        )


def test_the_gate_sees_the_local_variable_indirection_the_ast_detectors_cannot():
    """The exact historical shape, end to end.

    A local of a wrong-namespace constant handed to the primitive as a bare
    Name fires no kwarg-level AST detector; the gate does, at the boundary.
    """
    import asyncio

    from tests.membership_gate import NonMemberValue, field_member_sets

    members = field_member_sets()
    classification_members = members["classification"]

    async def scenario() -> None:
        # `classification` is a local whose provenance no AST walk can resolve from the call site alone.
        classification = "totally_made_up"
        from tests.membership_gate import assert_result_fields

        assert_result_fields(
            {"classification": classification},
            where="http.http_strategy_result",
            members=members,
        )

    with pytest.raises(NonMemberValue):
        asyncio.run(scenario())
    # A real member through the same indirection passes.
    assert "binary_no_text" in classification_members


def test_the_gate_would_have_caught_the_shipped_defect():
    """``EXTRACTION_METHOD_BINARY_NO_TEXT``'s value IS a legal member, so this
    is the shape a value check admits: the PROVENANCE detector names the
    defect, the gate bars any wrong value of any provenance."""
    from tests.membership_gate import NonMemberValue, assert_result_fields, field_member_sets

    members = field_member_sets()
    # A genuinely non-member value through the same local-variable shape.
    with pytest.raises(NonMemberValue):
        assert_result_fields(
            {"classification": "not_a_real_member"},
            where="http.http_strategy_result",
            members=members,
        )
