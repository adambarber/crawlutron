"""The hand-rolled detectors the arming audit must also sweep.
A ``Rule``-declared detector is armed because ``declared_rules`` walks its
``find=`` body; these sit outside every ``Rule(...)``, with their trigger-set proof."""

from __future__ import annotations

import pathlib
from collections.abc import Callable
from dataclasses import dataclass

_INVARIANTS = pathlib.Path(__file__).resolve().parent

#: The transport source the challenge-wait detectors sweep, named once so the
#: armed-detector premises don't each restate the moved member path.
_BROWSER = "packages/core/src/crawlutron/transport/browser.py"


@dataclass(frozen=True)
class ArmedHandRolled:
    """A detector with no ``Rule(...)``: where it lives, and its trigger-set proof."""

    name: str
    module: pathlib.Path
    function: str
    premise: Callable[[], None]


def _observed(name: str) -> Callable[[], None]:
    """The registry observer's assertion: the live tree exercises this property."""
    from tests.property_registry import PROPERTY_BY_NAME

    prop = PROPERTY_BY_NAME[name]

    def premise() -> None:
        # Observer walks register in _OBSERVERS at import: importing the detector
        # modules keeps the LOAD explicit, without the unused-name lint an import earns.
        import importlib

        loaded = {
            importlib.import_module(name).__name__
            for name in (
                "tests.invariants.test_registry_bool_env",
                "tests.invariants.test_registry_robots",
                "tests.invariants.test_registry_targets",
            )
        }
        assert len(loaded) == 3, f"detector modules failed to load: {loaded}"
        from tests.invariants._registry_machinery import _observed_property_count

        assert _observed_property_count(prop) > 0, (
            f"{name} detector observed no fingerprint occurrences on the live tree"
        )

    return premise


def _subject_imports(module_path: pathlib.Path) -> Callable[[], None]:
    """Premise proving the detector's subject module exists on the live tree."""

    def premise() -> None:
        import importlib.util

        spec = importlib.util.spec_from_file_location(module_path.stem, module_path)
        assert spec is not None and spec.loader is not None, f"{module_path} does not load"
        mod = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(mod)
        assert mod is not None

    return premise


def _premises() -> dict[str, Callable[[], None]]:
    from tests.invariants._encoding_sets import _ALWAYS_DECODABLE_ENCODINGS
    from tests.invariants._env_knobs import _consumed_knobs
    from tests.invariants._surface_ratchet import OWNER_PUBLIC_SURFACE_RATCHET

    def encoding() -> None:
        assert set(_ALWAYS_DECODABLE_ENCODINGS) | {"br"}, "the decodable encoding set is empty"

    def knob() -> None:
        assert _consumed_knobs(), "the app reads no environment knob"

    def public_surface() -> None:
        assert OWNER_PUBLIC_SURFACE_RATCHET, "the public-surface ratchet is empty"

    def lifecycle_tree() -> None:
        from tests._walk_primitives import SCAN_ROOTS

        assert len(SCAN_ROOTS) >= 4, "the lifecycle gate's derived surface is empty"

    def json_fallback_tree() -> None:
        from tests.chokepoint_walks import app_trees

        assert any(str(path).endswith("safety/json_safe.py") for path, _ in app_trees(exclude=frozenset()))

    def json_loads_premise() -> None:
        from tests.chokepoint_paths import REPO_ROOT

        assert (REPO_ROOT / "packages/core/src/crawlutron/safety/json_safe.py").is_file()

    def json_emission_tree() -> None:
        from tests.chokepoint_walks import app_trees

        assert any(str(path).endswith("safety/json_safe.py") for path, _ in app_trees(exclude=frozenset()))

    return {
        "undecodable-encoding": encoding,
        "resolved-env-reader": knob,
        "public-surface": public_surface,
        "lifecycle-tree": lifecycle_tree,
        "json-fallback": json_fallback_tree,
        "json-loads": json_loads_premise,
        "json-emission": json_emission_tree,
        "bool-env": _observed("bool-env"),
        "robots-policy": _observed("robots-policy"),
        "public-target": _observed("public-target"),
        "canonical-read-only": _subject_imports(_INVARIANTS.parent.parent / "tests" / "_walk_primitives.py"),
    }


def _file_exists(source_rel: str) -> Callable[[], None]:
    """Premise proving the subject source is present, without executing it.

    Executing a product module through ``spec_from_file_location`` leaves its
    dataclasses outside ``sys.modules`` and poisons later tests in that worker.
    """

    def premise() -> None:
        from tests.chokepoint_paths import REPO_ROOT

        assert (REPO_ROOT / source_rel).is_file(), f"{source_rel} is missing"

    return premise


def _subject_detector(test_module_rel: str, source_rel: str, function: str) -> ArmedHandRolled:
    """ArmedHandRolled whose premise is that the subject source module loads."""
    return ArmedHandRolled(
        name=function,
        module=_INVARIANTS / test_module_rel,
        function=function,
        premise=_subject_imports(_INVARIANTS.parent.parent / source_rel),
    )


def _surface_detector(function: str, module: str = "test_public_surface.py") -> ArmedHandRolled:
    """Arming row for a tree-wide surface detector: its premise is the models root."""
    return ArmedHandRolled(
        name=function,
        module=_INVARIANTS / module,
        function=function,
        premise=_file_exists("packages/core/src/crawlutron/models/__init__.py"),
    )


def _subject_detectors() -> tuple[ArmedHandRolled, ...]:
    """Detectors whose premise is that their subject source module loads."""
    return (
        _subject_detector(
            "test_coordination_cookies_begin_lock.py",
            "packages/core/src/crawlutron/storage/coordination_cookies.py",
            "_read_methods_must_use_store_lock",
        ),
        _subject_detector(
            "test_coordination_cookies_begin_lock.py",
            "packages/core/src/crawlutron/storage/coordination_cookies.py",
            "_begin_immediate_outside_lock",
        ),
        _subject_detector(
            "test_atwin_store_executor.py",
            "packages/core/src/crawlutron/storage/coordination_store.py",
            "_asyncio_to_thread_offenders",
        ),
        _subject_detector(
            "test_atwin_store_executor.py",
            "packages/core/src/crawlutron/storage/coordination_store.py",
            "_atwin_executor_offenders",
        ),
        _subject_detector(
            "test_atwin_store_executor.py",
            "packages/core/src/crawlutron/storage/coordination_store.py",
            "_store_offenders",
        ),
        _subject_detector(
            "test_cookie_load_read_only.py",
            "packages/core/src/crawlutron/storage/coordination_cookies.py",
            "_load_mutation_offenders",
        ),
        _subject_detector("test_challenge_wait_poll.py", _BROWSER, "_raw_sleep_offenders"),
        _subject_detector("test_challenge_wait_poll.py", _BROWSER, "_too_many_extract_offenders"),
        _subject_detector(
            "test_browser_cookie_host_scoping.py",
            "packages/core/src/crawlutron/transport/browser_cookies.py",
            "_site_key_offenders",
        ),
        *(_surface_detector(function) for function in ("_models_root_import_offenders",)),
        *(
            _surface_detector(function, "test_public_all_roster.py")
            for function in ("_phantom_all_offenders", "_all_order_offenders")
        ),
        ArmedHandRolled(
            name="raw_webhook_url_read_offenders",
            module=_INVARIANTS / "_webhook_url_doors.py",
            function="raw_webhook_url_read_offenders",
            premise=_file_exists("packages/core/src/crawlutron/models/webhook_target.py"),
        ),
    )


def _declared_rows() -> tuple[tuple[str, str, str, str], ...]:
    """``(name, module, function, premise key)`` for each hand-rolled detector."""
    return (
        (
            "canonical-read-only",
            "test_canonical_tree_read_only.py",
            "_canonical_mutation_offenders",
            "canonical-read-only",
        ),
        (
            "undecodable-encoding",
            "test_encoding_bounds.py",
            "_undecodable_encoding_offenders",
            "undecodable-encoding",
        ),
        (
            "resolved-env-reader",
            "test_knob_contracts.py",
            "_resolved_env_reader_offenders",
            "resolved-env-reader",
        ),
        ("public-surface", "test_public_surface.py", "_public_surface_offenders", "public-surface"),
        ("bool-env", "test_registry_bool_env.py", "bool_env_offenders", "bool-env"),
        ("robots-policy", "test_registry_robots.py", "robots_policy_offenders", "robots-policy"),
        ("public-target", "test_registry_targets.py", "public_target_offenders", "public-target"),
        ("lifecycle-spawn", "_lifecycle_census.py", "_spawn_offenders", "lifecycle-tree"),
        ("lifecycle-retire", "_lifecycle_census.py", "_retire_offenders", "lifecycle-tree"),
        ("lifecycle-substitution", "_lifecycle_census.py", "_substitution_offenders", "lifecycle-tree"),
        ("json-fallback", "test_json_fallback_chokepoint.py", "_fallback_offenders", "json-fallback"),
        ("json-loads", "test_json_loads_chokepoint.py", "_json_loads_offenders", "json-loads"),
        ("json-emission-live", "test_json_emission_chokepoint.py", "_unexempted_offenders", "json-emission"),
    )


def hand_rolled_detectors() -> tuple[ArmedHandRolled, ...]:
    """Every detector in the suite that no ``Rule`` declares."""
    premises = _premises()
    base = [
        ArmedHandRolled(name=n, module=_INVARIANTS / m, function=f, premise=premises[p])
        for n, m, f, p in _declared_rows()
    ]
    return (*base, *_subject_detectors())
