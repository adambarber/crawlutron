"""``crawlutron/admission/policy.py`` — the two read edges between policy and model.

``read_policy`` is total and repairs; ``validate_wire_policy`` rejects. The
repair is field-scoped, not a whole-policy default."""

from __future__ import annotations

import pytest
from pydantic import ValidationError

from crawlutron.admission import policy as policy_module
from crawlutron.admission.policy import (
    ERROR_CODE_BY_FIELD,
    PolicyTier,
    discovery_flags,
    read_policy,
    stored_policy,
    validate_wire_policy,
)
from crawlutron.config.settings import CrawlerSettings
from crawlutron.models.crawl_policy import CrawlPolicy
from crawlutron.models.crawl_policy_limits import CrawlPolicyLimits
from crawlutron.models.json_value import JsonValue

# A field the model will reject on its own, used wherever a test needs "this row has exactly one bad field"
# without hand-writing an invalid value inline.
_OVER_MAX_RETRIES = 999


class TestReadPolicyRepairsOnlyWhatFailed:
    """The repair is field-scoped: a rejected field defaults, its siblings live."""

    def test_a_rejected_field_falls_back_to_its_declared_default(self):
        resolved = read_policy({"limits": {"max_retries": _OVER_MAX_RETRIES}})

        assert resolved.limits.max_retries == CrawlPolicy().limits.max_retries

    def test_the_fields_the_caller_got_right_survive_the_rejection(self):
        """The defect: one bad bound returned defaults for the whole policy.

        A narrower timeout and a chosen strategy chain both have to outlive a
        bad retry count, or a typo widens the crawl instead of costing one field."""
        resolved = read_policy(
            {
                "strategies": ["BROWSER_HEADLESS"],
                "limits": {"timeout_seconds": 11, "max_retries": _OVER_MAX_RETRIES},
                "browser_profile": {"include_html": False, "viewport": "mobile"},
            }
        )

        assert resolved.limits.timeout_seconds == 11
        assert [strategy.value for strategy in resolved.strategies] == ["BROWSER_HEADLESS"]
        assert resolved.browser_profile == {"include_html": False, "viewport": "mobile"}

    def test_a_rejected_top_level_field_does_not_take_the_limits_with_it(self):
        resolved = read_policy({"headers": {"Cookie": "x=1"}, "limits": {"max_depth": 3, "max_pages": 500}})

        assert resolved.headers == {}
        assert (resolved.limits.max_depth, resolved.limits.max_pages) == (3, 500)

    def test_a_legacy_row_with_a_zero_bound_keeps_its_other_limits(self):
        """Rows the previous release persisted are inputs, not hypotheticals.

        The old write edge never bounded ``timeout_seconds``, so ``0`` is on
        disk in real rows; a rejected timeout must not cost the other limits."""
        resolved = read_policy(
            {
                "strategies": ["BROWSER_HEADLESS"],
                "limits": {"timeout_seconds": 0, "max_depth": 3, "max_pages": 500},
            }
        )

        assert resolved.limits.timeout_seconds == CrawlPolicy().limits.timeout_seconds
        assert (resolved.limits.max_depth, resolved.limits.max_pages) == (3, 500)

    def test_a_rejected_list_member_drops_the_whole_list(self):
        """Not the single element: removing one renumbers the rest.

        ``strategies`` is an ordered execution chain, so a dropped middle
        element silently promotes the next strategy into that position."""
        resolved = read_policy(
            {
                "strategies": ["HTTP_DECLARED_CRAWLER", "NOT_A_STRATEGY", "BROWSER_HEADLESS"],
                "limits": {"max_depth": 4},
            }
        )

        assert [strategy.value for strategy in resolved.strategies] == [
            strategy.value for strategy in CrawlPolicy().strategies
        ]
        assert resolved.limits.max_depth == 4

    def test_a_valid_policy_is_untouched(self):
        """The repair must not fire on input the model already accepts."""
        raw: dict[str, JsonValue] = {
            "strategies": ["BROWSER_HEADLESS"],
            "limits": {"max_depth": 2, "max_pages": 9},
        }

        assert read_policy(raw) == CrawlPolicy.model_validate(raw)

    def test_an_already_built_model_is_returned_as_it_stands(self):
        model = CrawlPolicy.model_validate({"limits": {"max_depth": 2}})

        assert read_policy(model) is model


class TestReadPolicyIsTotal:
    """By contract it cannot raise, so every shape has to have an answer."""

    @pytest.mark.parametrize("raw", [None, 17, "text", ["a"], {"limits": "not a mapping"}])
    def test_every_non_policy_shape_resolves_to_a_policy(self, raw):
        assert isinstance(read_policy(raw), CrawlPolicy)

    def test_a_limits_that_is_not_a_mapping_keeps_the_other_fields(self):
        """Wrong-shaped is not the same as unreadable.

        A bad ``limits`` used to raise ``TypeError`` and 500; it must stay a
        field-level rejection, so the strategy chain beside it survives."""
        resolved = read_policy({"limits": "not a mapping", "strategies": ["BROWSER_HEADLESS"]})
        assert [strategy.value for strategy in resolved.strategies] == ["BROWSER_HEADLESS"]

    def test_read_policy_leaves_the_callers_mapping_alone(self):
        """The API layer echoes this payload back, so repairing in place would
        change what the caller sent them."""
        raw: dict[str, JsonValue] = {"limits": {"max_retries": _OVER_MAX_RETRIES, "max_depth": 4}}

        read_policy(raw)

        assert raw == {"limits": {"max_retries": _OVER_MAX_RETRIES, "max_depth": 4}}


class TestValidateWirePolicyRejects:
    """The API edge. It does not repair — a caller error is reported, not guessed at."""

    @pytest.mark.parametrize(
        ("field", "value", "code"),
        [
            ("limits", {"timeout_seconds": 200}, "invalid_policy_limits"),
            ("limits", {"max_depth": 99}, "invalid_policy_limits"),
            ("limits", {"max_retries": _OVER_MAX_RETRIES}, "invalid_policy_limits"),
            ("scope_regex", "a" * 257, "invalid_policy"),
            ("scope", "   ", "invalid_policy"),
            ("scope", "ftp://example.com/", "invalid_policy"),
            ("headers", {"Cookie": "x=1"}, "invalid_policy_headers"),
            ("credentials", {"https://H.test": {"bearer_token": "t"}}, "invalid_policy_credentials"),
            ("strategies", ["NOT_A_STRATEGY"], "invalid_policy_strategy"),
            ("strategies", "BROWSER_HEADLESS", "invalid_policy_strategies"),
        ],
    )
    def test_rejection_carries_the_documented_code(self, field, value, code):
        with pytest.raises(ValueError, match=code):
            validate_wire_policy({field: value})

    def test_a_good_policy_validates_to_the_model(self):
        validated = validate_wire_policy({"strategies": ["BROWSER_HEADLESS"], "limits": {"max_depth": 2}})

        assert isinstance(validated, CrawlPolicy)
        assert validated.limits.max_depth == 2

    def test_validate_wire_policy_leaves_the_callers_mapping_alone(self):
        raw: dict[str, JsonValue] = {"limits": {}}

        validate_wire_policy(raw)

        assert raw == {"limits": {}}

    def test_an_absent_max_pages_becomes_the_documented_default(self):
        """Both edges resolve an absent ``max_pages`` to the documented default."""
        assert validate_wire_policy({"limits": {}}).limits.max_pages == policy_module.DEFAULT_MAX_PAGES
        assert read_policy({"limits": {}}).limits.max_pages == policy_module.DEFAULT_MAX_PAGES

    def test_an_omitted_max_pages_and_an_explicit_default_agree(self):
        """#313: an omitted ``max_pages`` resolves the same as an explicit 100."""
        omitted = read_policy({"limits": {}})
        explicit = read_policy({"limits": {"max_pages": policy_module.DEFAULT_MAX_PAGES}})

        assert omitted == explicit
        assert omitted.limits.max_pages == policy_module.DEFAULT_MAX_PAGES

    def test_an_explicit_zero_stays_unbounded(self):
        """#313: an explicit ``0`` keeps the model's unbounded, never default."""
        assert read_policy({"limits": {"max_pages": 0}}).limits.max_pages == 0


class TestErrorCodeTable:
    """The per-field codes are derived from the model's declaration, so the
    table is pinned against it rather than trusted."""

    def test_every_model_field_names_a_code(self):
        """Gap direction is the one that bites.

        A model field with no code falls through to ``invalid_policy`` -- told
        wrong without being told which part; four fields were in that state."""
        assert set(CrawlPolicy.model_fields) - set(ERROR_CODE_BY_FIELD) == set()

    def test_every_code_names_a_model_field(self):
        """The other half: a row for a field that no longer exists is a code the
        table promises for one shape and cannot decide for another."""
        assert set(ERROR_CODE_BY_FIELD) - set(CrawlPolicy.model_fields) == set()

    def test_a_deeper_failure_reports_its_own_block_not_the_outer_one(self):
        """A bad ``limits.max_depth`` is a limits problem, even when a
        top-level field failed too -- the caller needs the specific answer."""
        with pytest.raises(ValueError, match="invalid_policy_limits"):
            validate_wire_policy({"headers": {"Cookie": "x=1"}, "limits": {"max_depth": 99}})


class TestScopeIsValidatedAtTheBoundary:
    """An empty scope used to read as unrestricted, so the wire admitted a policy
    whose restriction the crawl silently dropped: fail-open at the boundary."""

    @pytest.mark.parametrize(
        "value",
        [
            "",
            "   ",
            "\t\n",
            "javascript:alert(1)",
            "ftp://example.com/",
            "https://",
            "https://exa mple.com",
            "example.com",
            # A credential belongs in policy.credentials, and a port must be one urlsplit accepts.
            "https://user:pw@example.com/",
            "https://example.com:99999/",
        ],
    )
    def test_the_model_refuses_a_scope_it_cannot_parse(self, value):
        with pytest.raises(ValidationError):
            CrawlPolicy.model_validate({"scope": value})

    def test_a_padded_scope_is_normalized_rather_than_refused(self):
        """Surrounding whitespace is not the caller's intent, so the boundary strips
        it; only a scope with nothing left is refused."""
        assert (
            CrawlPolicy.model_validate({"scope": "  https://example.com/a  "}).scope
            == "https://example.com/a"
        )

    @pytest.mark.parametrize(
        "scope",
        ["https://example.com", "https://example.com/path/", "http://127.0.0.1:8000/"],
    )
    def test_a_parseable_scope_is_admitted_unchanged(self, scope):
        """Shape is the model's business; whether the host is reachable is the
        deployment's, decided at the admission door with its own policy."""
        assert CrawlPolicy.model_validate({"scope": scope}).scope == scope

    def test_an_absent_scope_stays_the_unrestricted_answer(self):
        assert CrawlPolicy.model_validate({}).scope is None
        assert CrawlPolicy.model_validate({"scope": None}).scope is None

    def test_the_read_edge_repairs_an_empty_stored_scope_to_unrestricted(self):
        """Rows persisted before the boundary existed carry the empty string; the
        read edge drops the field, which is the same unrestricted answer."""
        assert read_policy({"scope": ""}).scope is None

    def test_the_read_edge_never_widens_a_stored_scope_it_cannot_parse(self):
        """Deleting a restriction widens a crawl, unlike deleting a bound: a non-empty
        scope the model refuses is carried as stated, so the door refuses the job."""
        assert read_policy({"scope": "ftp://example.com/"}).scope == "ftp://example.com/"
        assert read_policy({"scope": "example.com"}).scope == "example.com"

    def test_a_stored_scope_that_is_not_text_is_carried_as_its_declared_text(self):
        """A row written outside the wire can hold any JSON value; its text is what the
        door refuses, and dropping it would widen the crawl exactly as a bad string does."""
        assert read_policy({"scope": 5}).scope == "5"


class TestOperatorTier:
    """A deployment's default must be the same number on the API and job paths."""

    def _tier(self, **overrides: str) -> PolicyTier:
        return PolicyTier.from_settings(CrawlerSettings.from_mapping(overrides))

    def test_an_omitted_limit_takes_the_deployment_default(self):
        resolved = read_policy({}, self._tier(CRAWLUTRON_DEFAULT_TIMEOUT_SECONDS="77"))

        assert resolved.limits.timeout_seconds == 77

    def test_a_stated_limit_is_never_overwritten_by_the_deployment_default(self):
        resolved = read_policy(
            {"limits": {"timeout_seconds": 11}},
            self._tier(CRAWLUTRON_DEFAULT_TIMEOUT_SECONDS="77"),
        )

        assert resolved.limits.timeout_seconds == 11

    def test_the_tier_is_bounded_by_the_same_declaration_the_model_uses(self):
        """An operator cannot install a value a caller would be rejected for.

        Otherwise the deployment is a hole in the model; the bound is read from
        the annotation rather than a restated copy that drifts."""
        tier = self._tier(
            CRAWLUTRON_DEFAULT_TIMEOUT_SECONDS="500",
            CRAWLUTRON_DEFAULT_MAX_RETRIES="50",
        )

        assert _within_model_bounds("timeout_seconds", tier.timeout_seconds)
        assert _within_model_bounds("max_retries", tier.max_retries)

    def test_both_edges_resolve_the_same_omitted_limit(self):
        """The two call sites answer the same deployment with one policy.

        The settings argument once let the job path use the model default while
        ``/v1/crawl`` used the operator tier -- no test compared them."""
        tier = self._tier(CRAWLUTRON_DEFAULT_TIMEOUT_SECONDS="77")
        stored_row = read_policy({}, tier).model_dump()

        assert read_policy({}, tier).limits == read_policy(stored_row, tier).limits

    def test_no_tier_means_the_model_defaults(self):
        """No operator tier yields model defaults, with the #313 max_pages default."""
        resolved = read_policy({})
        model = CrawlPolicy()
        assert resolved.limits.timeout_seconds == model.limits.timeout_seconds
        assert resolved.limits.max_retries == model.limits.max_retries
        assert resolved.limits.max_pages == policy_module.DEFAULT_MAX_PAGES


class TestDiscoveryFlags:
    """The optional block resolved once, so "absent" cannot become "on"."""

    def test_absent_means_off(self):
        assert discovery_flags(read_policy({})) == (False, False, False)

    def test_a_named_channel_is_on_and_the_rest_are_off(self):
        resolved = read_policy({"discovery": {"robots": True}})

        assert discovery_flags(resolved) == (True, False, False)

    def test_a_rejected_discovery_block_does_not_enable_anything(self):
        """The failure mode this function exists to stop.

        The block used to default every channel to on for rows written before
        the field existed; a rejected block must land on off, not a grant."""
        resolved = read_policy({"discovery": {"not_a_channel": True}, "limits": {"max_depth": 2}})

        assert discovery_flags(resolved) == (False, False, False)
        assert resolved.limits.max_depth == 2


class TestStoredPolicy:
    """The write edge, mirroring the read edge in the other direction."""

    def test_a_dict_round_trips_through_the_read_edge(self):
        raw: dict[str, JsonValue] = {"strategies": ["BROWSER_HEADLESS"], "limits": {"max_depth": 2}}

        assert read_policy(stored_policy(raw)) == read_policy(raw)

    def test_a_model_round_trips_as_its_own_dump(self):
        model = read_policy({"strategies": ["BROWSER_HEADLESS"]})

        assert stored_policy(model) == model.model_dump()

    def test_a_corrupt_row_stores_the_repaired_policy_not_the_corrupt_text(self):
        """What goes on disk is what the model accepts, not the corrupt text."""
        assert stored_policy({"limits": {"max_retries": _OVER_MAX_RETRIES}}) == read_policy({}).model_dump()

    def test_a_marker_credential_row_refuses_typed_not_repaired(self):
        """A reloaded row whose credential carries the redaction marker is not a
        repairable malformed field: repair would silently drop the credential and
        resume unauthenticated. The read edge refuses typed, naming the field."""
        with pytest.raises(ValueError, match="credentials\\[https://example\\]\\.token.*redacted marker"):
            read_policy({"credentials": {"https://example": {"kind": "bearer", "token": "[REDACTED]"}}})

    @pytest.mark.parametrize(
        ("value", "expected"),
        [
            ("[REDACTED]", True),
            ("prefix [REDACTED]", True),
            ("[REDACTED]suffix", True),
            ("live-token", False),
            ("", False),
        ],
    )
    def test_redacted_marker_predicate_positive_and_negative_rows(self, value, expected):
        """Kills mutant: substring check replaced by an arm that trusts a marker prefix."""
        from safe_url.redaction_outcome import contains_redacted_marker

        assert contains_redacted_marker(value) is expected

    def test_live_credential_row_round_trips_quietly(self):
        """Quiet row: a live credential with no marker is preserved exactly."""
        credential = read_policy(
            {"credentials": {"https://example": {"kind": "bearer", "token": "live-token"}}}
        ).credentials["https://example"]
        assert credential.token is not None
        assert credential.token.get_secret_value() == "live-token"


@pytest.mark.parametrize(
    "shape", [None, 17, "text", ["a"], {"limits": "nope"}, {"limits": {"max_depth": -1}}]
)
def test_read_policy_does_not_call_model_validate_with_a_raw_model(shape) -> None:
    """Guard against the total edge quietly becoming a raising one.

    ``read_policy`` runs on the job control loop, where an exception crashes
    the job rather than the request; totality is the contract."""
    try:
        read_policy(shape)
    except ValidationError:
        pytest.fail(f"read_policy raised ValidationError for {shape!r}")


def _within_model_bounds(field: str, value: int) -> bool:
    """Is ``value`` inside the ``ge``/``le`` the model declares for ``field``?"""
    for meta in CrawlPolicyLimits.model_fields[field].metadata:
        if (lower := getattr(meta, "ge", None)) is not None and value < lower:
            return False
        if (upper := getattr(meta, "le", None)) is not None and value > upper:
            return False
    return True
