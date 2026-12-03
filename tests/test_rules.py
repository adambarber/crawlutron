"""The rule framework's own contract: a rule cannot be half-declared.

A framework that generates the tests can quietly stop the tests from
enforcing anything; this file proves that cannot happen."""

from __future__ import annotations

import ast
import pathlib
from collections.abc import Callable, Iterable, Sequence
from typing import TypedDict, Unpack, cast

import pytest

from tests.chokepoint_walks import trees_under
from tests.rule_census import (
    PLAIN_ASSERTION_CEILING,
    PLAIN_ASSERTION_SET,
    as_relative,
    ast_scanning_modules,
    constructs,
    plain_assertion_modules,
)
from tests.rules import Bites, Detector, Proof, Registry, Rule, Silent, Trips


def _calls_urljoin(tree: ast.Module, path: pathlib.Path) -> list[str]:
    return [
        f"{path}:{node.lineno}: raw urljoin"
        for node in ast.walk(tree)
        if isinstance(node, ast.Call) and isinstance(node.func, ast.Name) and node.func.id == "urljoin"
    ]


def _every_or(tree: ast.Module, path: pathlib.Path) -> list[str]:
    """A maximally over-eager detector: flags every ``or``, joined or not."""
    return [
        f"{path}:{node.lineno}: an or"
        for node in ast.walk(tree)
        if isinstance(node, ast.BoolOp) and isinstance(node.op, ast.Or)
    ]


class _UrljoinRuleKwargs(TypedDict, total=False):
    """The Rule fields a test overrides, spelled against the framework's own
    aliases so the overrides are checked, not splatted as ``object`` values."""

    name: str
    find: Detector
    bite: Callable[[], Proof | Sequence[Proof]]
    summary: str
    excludes: frozenset[str]
    clean: Callable[[], Sequence[str | Silent]]
    scope: Callable[..., Iterable[tuple[pathlib.Path, ast.Module]]]
    allow_empty: bool
    empty_reason: str


def _urljoin_rule(**overrides: Unpack[_UrljoinRuleKwargs]) -> Rule:
    kwargs: _UrljoinRuleKwargs = {
        "name": "no_raw_urljoin",
        "find": _calls_urljoin,
        "bite": lambda: "def f(a, b):\n    return urljoin(a, b)\n",
        "summary": "URLs are joined only through the chokepoint",
        "excludes": frozenset(),
    }
    kwargs.update(overrides)
    return Rule(**kwargs)


class TestBiteIsRequiredByConstruction:
    """The framework's central claim, tested rather than asserted in a docstring."""

    def test_a_rule_without_a_bite_cannot_be_constructed(self):
        # The deliberate omission IS the subject: the Callable[..., Rule] view of
        # the constructor documents the intent, so no suppression is needed.
        omitting_ctor = cast("Callable[..., Rule]", Rule)
        with pytest.raises(TypeError):
            omitting_ctor(name="no_bite", find=_calls_urljoin)

    def test_the_missing_argument_is_named(self):
        """A bare TypeError does not say which of the two required fields was absent."""
        omitting_ctor = cast("Callable[..., Rule]", Rule)
        with pytest.raises(TypeError, match="bite"):
            omitting_ctor(name="no_bite", find=_calls_urljoin)

    def test_passing_bite_positionally_is_enough(self):
        rule = Rule("no_raw_urljoin", _calls_urljoin, lambda: "urljoin(a, b)\n")
        assert rule.name == "no_raw_urljoin"


class TestBiteProof:
    def test_a_rule_whose_bite_does_not_fire_is_reported_as_enforcing_nothing(self):
        """The failure this framework exists to prevent, named in its own words."""
        dead = _urljoin_rule(bite=lambda: "def f():\n    return 1\n")
        with pytest.raises(AssertionError, match="enforcing nothing"):
            dead.check_bites()

    def test_a_bite_that_does_not_parse_is_a_broken_proof_not_a_broken_rule(self):
        with pytest.raises(AssertionError, match="does not parse"):
            _urljoin_rule(bite=lambda: "def f(:\n").check_bites()

    def test_a_working_rule_passes_its_own_proof(self):
        _urljoin_rule().check_bites()

    def test_every_declared_bite_must_fire_not_just_the_first(self):
        """A rule with one firing and one dead proof is a rule with a hole.

        Reporting only the first would let a later spelling of the same
        mistake go unwatched."""
        half = _urljoin_rule(bite=lambda: ("urljoin(a, b)\n", "def f():\n    return 1\n"))
        with pytest.raises(AssertionError, match="did NOT fire"):
            half.check_bites()

    def test_a_single_bite_string_is_accepted_as_a_sequence_of_one(self):
        _urljoin_rule(bite=lambda: "urljoin(a, b)\n").check_bites()

    def test_a_rule_declaring_no_proof_at_all_cannot_be_checked(self):
        """A vacuous bite is the gate that reports green while governing nothing.

        This is #1100's shape: the rule was declared with ``bite=lambda: ()``, the
        audit ran zero proofs, and nothing said so."""
        with pytest.raises(AssertionError, match="declares no bite proof"):
            _urljoin_rule(bite=lambda: ()).check_bites()


class TestMarkerAndCountProofs:
    """``assert_detector`` proved three things; the rule must not prove fewer.

    A bare source only shows the detector fires -- satisfied by a detector
    matching everything or a decayed message. These shapes carry that proof."""

    def test_a_marker_that_is_absent_from_the_offender_is_reported(self):
        rule = _urljoin_rule(bite=lambda: Bites("urljoin(a, b)\n", marker="safe_urljoin"))
        with pytest.raises(AssertionError, match="no offender"):
            rule.check_bites()

    def test_a_marker_that_is_present_passes(self):
        rule = _urljoin_rule(bite=lambda: Bites("urljoin(a, b)\n", marker="raw urljoin"))
        rule.check_bites()

    def test_a_detector_that_fires_twice_on_one_shape_is_reported(self):
        """The over-broad case, caught at the proof rather than in production.

        ``a or b or c`` is one ``BoolOp``, so a detector that flags ``or``
        rightly reports it once; two separate expressions are two findings."""
        rule = _urljoin_rule(
            find=_every_or,
            bite=lambda: Bites("a = urljoin(x, y) or x\nb = x or y\n", marker="an or"),
        )
        with pytest.raises(AssertionError, match="expected 1 offender"):
            rule.check_bites()

    def test_an_exact_trip_count_passes(self):
        rule = _urljoin_rule(find=_every_or, bite=lambda: Trips("urljoin(a, b) or a\n", count=1))
        rule.check_bites()

    def test_a_wrong_trip_count_is_reported(self):
        rule = _urljoin_rule(find=_every_or, bite=lambda: Trips("urljoin(a, b) or a\n", count=3))
        with pytest.raises(AssertionError, match="expected 3 offender"):
            rule.check_bites()

    def test_a_zero_trip_count_is_refused_rather_than_satisfied(self):
        """Zero has its own spelling: a source that must not fire belongs in clean."""
        rule = _urljoin_rule(find=_every_or, bite=lambda: Trips("nothing()\n", count=0))
        with pytest.raises(ValueError, match="belongs in clean"):
            rule.check_bites()

    def test_a_marker_and_a_count_can_be_required_together(self):
        """Both halves at once, which is what most migrated proofs actually assert.

        ``Trips`` states the count, ``Bites`` the message; neither alone is the
        claim, and nearly every bite test asserts both."""
        rule = _urljoin_rule(
            find=_every_or,
            bite=lambda: Bites("a = urljoin(x, y) or x\nb = x or y\n", marker="an or", count=2),
        )
        rule.check_bites()

    def test_a_count_below_what_was_found_is_reported_with_the_marker_too(self):
        rule = _urljoin_rule(
            find=_every_or,
            bite=lambda: Bites("a = urljoin(x, y) or x\nb = x or y\n", marker="an or", count=3),
        )
        with pytest.raises(AssertionError, match="expected 3 offender"):
            rule.check_bites()

    def test_a_matching_count_with_a_missing_marker_is_still_reported(self):
        """The marker is checked against a real offender, not against the count.

        A count of 2 with a marker no offender carries is the combination the
        two checks exist to catch independently."""
        rule = _urljoin_rule(
            find=_every_or,
            bite=lambda: Bites("a = urljoin(x, y) or x\nb = x or y\n", marker="no-such-marker", count=2),
        )
        with pytest.raises(AssertionError, match="no offender"):
            rule.check_bites()


class TestLookalikes:
    def test_a_lookalike_the_detector_flags_is_reported(self):
        """ "Flags innocent code" is a failure, not a warning.

        A rule that fires on everything passes its own bite; the lookalike
        half is what catches it."""
        # A deliberately over-eager detector: every `or`, whatever it joins. It passes a bite about `or` by
        # construction, which is precisely why the looksalike is the half that catches it.
        overeager = _urljoin_rule(find=_every_or, bite=lambda: "urljoin(a, b) or a\n")
        assert overeager.looksalikes() == ()  # no looksalikes declared yet

        with_lookalike = Rule(
            name="overeager",
            find=_every_or,
            bite=lambda: "urljoin(a, b) or a\n",
            clean=lambda: ["def f(a, b):\n    return a or b\n"],
        )
        with pytest.raises(AssertionError, match="lookalike"):
            with_lookalike.check_bites()

    def test_a_spared_lookalike_passes(self):
        rule = _urljoin_rule(clean=lambda: ("def f(a, b):\n    return safe(a, b)\n",))
        rule.check_bites()

    def test_a_rule_without_lookalikes_checks_none(self):
        _urljoin_rule().check_bites()


class TestCleanCheck:
    def _trees(self, source: str) -> list[tuple[pathlib.Path, ast.Module]]:
        return [(pathlib.Path("packages/core/crawlutron/x.py"), ast.parse(source))]

    def test_a_tree_with_no_offenders_passes(self):
        _urljoin_rule().check_clean(self._trees("def f():\n    return 1\n"))

    def test_an_offending_tree_names_the_file_the_line_and_the_property(self):
        with pytest.raises(AssertionError) as caught:
            _urljoin_rule().check_clean(self._trees("def f(a, b):\n    return urljoin(a, b)\n"))
        message = str(caught.value)
        assert "packages/core/crawlutron/x.py" in message
        assert "raw urljoin" in message
        assert "URLs are joined only through the chokepoint" in message

    def test_the_owner_is_excluded_by_default(self):
        """Sanctioned basenames keep a rule from failing on the owner that defines it."""
        rule = _urljoin_rule(excludes=frozenset({"validation.py"}))
        rule.check_clean(
            [(pathlib.Path("packages/core/crawlutron/safety/validation.py"), ast.parse("urljoin(a, b)\n"))]
        )


class TestRuleScope:
    """A rule's tree is a property of the rule, not of whoever sweeps it.

    A test-tree rule swept over ``app/`` finds nothing and reports green -- a
    rule enforcing nothing while looking like it enforces something."""

    @staticmethod
    def _planted(tmp_path: pathlib.Path, source: str) -> pathlib.Path:
        target = tmp_path / "x.py"
        target.write_text(source, encoding="utf-8")
        return target

    def _planted_urljoin_rule(self, tmp_path: pathlib.Path):
        """Plant the two-arg urljoin function; a rule swept over the plant's tree."""
        self._planted(tmp_path, "def f(a, b):\n    return urljoin(a, b)\n")
        return _urljoin_rule(scope=lambda *, exclude: trees_under(tmp_path))

    def test_a_rule_declares_the_tree_it_is_swept_over(self, tmp_path):
        rule = self._planted_urljoin_rule(tmp_path)
        with pytest.raises(AssertionError) as caught:
            Registry((rule,)).check_all_clean()
        assert "x.py" in str(caught.value)

    def test_the_scope_is_honoured_by_check_all_clean_and_not_only_by_scan(self, tmp_path):
        """The registry path is the one the migrated files actually use.

        ``Rule.scan`` and ``Registry.check_all_clean`` are separate callers of
        the same sweep; both have to read the declared scope."""
        rule = self._planted_urljoin_rule(tmp_path)
        with pytest.raises(AssertionError):
            rule.scan()

    def test_a_violation_outside_the_declared_scope_is_not_reported(self, tmp_path):
        """The scope narrows the sweep; it does not widen it to everything.

        A scope over an empty directory must find nothing in the file beside
        it -- that distinguishes "swept where it said" from "swept more"."""
        self._planted(tmp_path, "def f(a, b):\n    return urljoin(a, b)\n")
        empty = tmp_path / "clean"
        empty.mkdir()
        rule = _urljoin_rule(
            scope=lambda *, exclude: trees_under(empty),
            allow_empty=True,
            empty_reason=(
                "scope is an empty directory used only to test that violations outside it are not reported"
            ),
        )
        Registry((rule,)).check_all_clean()

    def test_the_exclude_set_reaches_the_scope_walker(self, tmp_path):
        """A scope that is handed an empty exclude set cannot honour one.

        The owner of a chokepoint is sanctioned by basename, and a scope that
        ignores the exclude set would sweep the owner it is meant to spare.
        """
        self._planted(tmp_path, "def f(a, b):\n    return urljoin(a, b)\n")
        seen: list[frozenset[str]] = []

        def recording(*, exclude):
            seen.append(exclude)
            return trees_under(tmp_path)

        rule = _urljoin_rule(scope=recording, excludes=frozenset({"x.py"}))
        rule.scan()
        assert seen == [frozenset({"x.py"})]


class TestAProofStatesWhichModuleItRunsIn:
    """A detector keyed on a file's path is two claims, and one path holds one.

    ``at`` exists because "correct" and "correct in this file" are different
    claims; both halves must run, so the location is per proof."""

    OWNER = pathlib.Path("/repo/app/owner.py")
    ELSEWHERE = pathlib.Path("/repo/crawlutron/transport/other.py")
    SOURCE = "class R:\n    async def close(self):\n        self._browser = None\n"

    @staticmethod
    def _clears_somewhere(tree, path):
        return (
            ["cleared outside the chokepoint"]
            if any(isinstance(n, ast.Assign) for n in ast.walk(tree))
            else []
        )

    def _only_in_owner(self, tree, path):
        return self._clears_somewhere(tree, path) if path.name == "owner.py" else []

    def _rule(self, *, clean=None, **overrides):
        return Rule(
            name="path-keyed",
            find=self._only_in_owner,
            bite=lambda: Bites(self.SOURCE, "chokepoint", at=self.OWNER),
            clean=clean,
            **overrides,
        )

    def test_a_bite_proof_runs_where_it_says(self):
        self._rule(clean=lambda: (Silent(self.SOURCE, at=self.ELSEWHERE),)).check_bites()

    def test_proving_at_the_default_path_instead_does_not_count_as_the_second_half(self):
        """A ``Silent`` at the firing path proves the same thing twice.

        The rule looks fully proved while the files the detector ignores have
        never been swept once."""
        with pytest.raises(TypeError, match="somewhere else"):
            self._rule(clean=lambda: (Silent(self.SOURCE, at=self.OWNER),))

    def test_a_path_keyed_rule_without_any_clean_proof_cannot_be_constructed(self):
        with pytest.raises(TypeError, match="somewhere else"):
            self._rule()

    def test_a_rule_that_places_nothing_is_not_required_to_have_a_second_half(self):
        """``at`` is what raises the bar, so a rule that never uses it is unaffected."""
        Rule(name="plain", find=self._only_in_owner, bite=lambda: Bites(self.SOURCE, "chokepoint"))

    def test_a_silent_that_fires_is_reported_rather_than_ignored(self):
        """The proof is run at the path it names, not merely counted as declared.

        A detector that fires everywhere with a ``Silent`` naming a quiet module
        is the false-negative shape: the second half was never actually run."""
        with pytest.raises(AssertionError, match="must not fire"):
            Rule(
                name="path-keyed",
                find=self._clears_somewhere,
                bite=lambda: Bites(self.SOURCE, "chokepoint", at=pathlib.Path("/repo/app/other.py")),
                clean=lambda: (Silent(self.SOURCE, at=self.OWNER),),
            ).check_bites()

    def test_a_silent_is_not_flattened_into_the_lookalikes(self):
        """A lookalike promises "spared everywhere"; a ``Silent`` promises one module.

        Folding them together would assert the stronger claim unproved."""
        rule = self._rule(clean=lambda: (Silent(self.SOURCE, at=self.ELSEWHERE), "x = 1"))
        assert rule.looksalikes() == ("x = 1",)

    def test_a_string_lookalike_still_runs_beside_a_silent(self):
        self._rule(
            clean=lambda: (Silent(self.SOURCE, at=self.ELSEWHERE), "x = 1"),
        ).check_bites()


class TestRegistryReportsEveryFailure:
    """One failing rule must not hide the other twenty."""

    def test_every_violated_rule_is_reported_in_one_run(self):
        registry = Registry(
            (
                _urljoin_rule(name="dead_one", bite=lambda: "def f():\n    return 1\n"),
                _urljoin_rule(name="dead_two", bite=lambda: "def f():\n    return 1\n"),
            )
        )
        with pytest.raises(AssertionError, match="2 rule"):
            registry.check_all_bite()

    def test_a_healthy_registry_reports_nothing(self):
        Registry((_urljoin_rule(),)).check_all_bite()


class TestAstScanningIdiom:
    """Class A: an AST-scanning invariant must construct a Registry, or its detector is unfenced."""

    def test_every_ast_scanning_invariant_constructs_a_registry(self):
        found = ast_scanning_modules()
        assert not found, (
            f"{len(found)} invariant module(s) declare a Rule but never construct a Registry: "
            + ", ".join(as_relative(found))
        )

    @pytest.mark.parametrize("symbol", ("Rule", "Registry"))
    def test_an_import_only_reference_is_not_a_constructor(self, symbol):
        assert not constructs(symbol, ast.parse(f"from tests.rules import {symbol}\n"))

    @pytest.mark.parametrize("symbol", ("Rule", "Registry"))
    def test_a_dead_binding_is_not_a_constructor(self, symbol):
        assert not constructs(symbol, ast.parse(f"from tests.rules import {symbol}\nB = {symbol}\n"))

    @pytest.mark.parametrize("symbol", ("Rule", "Registry"))
    def test_an_aliased_class_constructor_is_counted(self, symbol):
        assert constructs(symbol, ast.parse(f"from tests.rules import {symbol} as S\nB = S(())\n"))

    @pytest.mark.parametrize("symbol", ("Rule", "Registry"))
    def test_an_aliased_module_constructor_is_counted(self, symbol):
        source = f"import tests.rules as rules\nB = rules.{symbol}(())\n"
        assert constructs(symbol, ast.parse(source))

    def test_a_planted_rule_only_module_is_named(self, tmp_path):
        (tmp_path / "test_planted_rule_only.py").write_text(
            "from tests.rules import Rule\nRULE = Rule('x', lambda: [], lambda: 'x = 1')\n",
            encoding="utf-8",
        )
        (tmp_path / "test_planted_registry.py").write_text(
            "from tests.rules import Registry\nRULES = Registry(())\n", encoding="utf-8"
        )
        assert [path.name for path in ast_scanning_modules(tmp_path)] == ["test_planted_rule_only.py"]


class TestPlainAssertionAdmission:
    """Class B: config/runtime assertions are admitted by name, never faked as Rules."""

    def test_no_new_plain_assertion_module(self):
        found = set(as_relative(plain_assertion_modules()))
        assert not (new := found - PLAIN_ASSERTION_SET), (
            "new plain assertion invariant(s) must be admitted by name in #1474's set: "
            + ", ".join(sorted(new))
        )

    def test_no_stale_admitted_path(self):
        found = set(as_relative(plain_assertion_modules()))
        assert not (stale := PLAIN_ASSERTION_SET - found), (
            "admitted path(s) now construct a Rule or Registry; remove them from the named set: "
            + ", ".join(sorted(stale))
        )

    def test_the_plain_assertion_ceiling_is_not_stale(self):
        found = plain_assertion_modules()
        assert len(found) == PLAIN_ASSERTION_CEILING, (
            f"plain assertion ceiling {PLAIN_ASSERTION_CEILING} is stale; tree has {len(found)} module(s): "
            + ", ".join(as_relative(found))
        )

    def test_a_planted_plain_module_is_separate_from_class_a(self, tmp_path):
        (tmp_path / "test_planted_plain.py").write_text("def test_x():\n    assert True\n", encoding="utf-8")
        (tmp_path / "test_planted_rule_only.py").write_text(
            "from tests.rules import Rule\nRULE = Rule('x', lambda: [], lambda: 'x = 1')\n",
            encoding="utf-8",
        )
        assert [path.name for path in plain_assertion_modules(tmp_path)] == ["test_planted_plain.py"]
        assert [path.name for path in ast_scanning_modules(tmp_path)] == ["test_planted_rule_only.py"]
