"""#542: zero module-level import cycles, gated here (see scripts/module_graph)."""

from __future__ import annotations

from collections.abc import Mapping

from scripts.module_graph import build_graph, cycles


def test_no_runtime_import_cycles() -> None:
    """Zero module-level import cycles; the message names every offender chain.

    Red-first proof: at pre-#542 HEAD this failed with the 9 existing cycles,
    each resolved by an ownership move (see issue #542 body).
    """
    modules, _importers = build_graph()
    found = cycles(modules)
    offenders = "\n".join(" -> ".join(cycle) for cycle in found)
    assert not found, f"module-level import cycles detected ({len(found)}):\n{offenders}"


def test_gate_bites_on_a_planted_cycle() -> None:
    """The gate is not vacuous: a planted two-module runtime cycle goes red."""
    planted = {
        "crawlutron.api.planted_a": {"crawlutron.api.planted_b", "crawlutron.vocabulary.taxonomy"},
        "crawlutron.api.planted_b": {"crawlutron.api.planted_a"},
        "crawlutron.vocabulary.taxonomy": set(),
    }
    found = cycles(planted)
    offenders = "\n".join(" -> ".join(cycle) for cycle in found)
    assert found, "expected the planted cycle to be detected"
    assert any(
        "crawlutron.api.planted_a" in cycle and "crawlutron.api.planted_b" in cycle for cycle in found
    ), offenders


class _CountingMapping(Mapping[str, frozenset[str]]):
    """A Mapping that counts lookups so cycle work stays measurable without timing."""

    def __init__(self, data: dict[str, frozenset[str]]) -> None:
        self._data = dict(data)
        self.lookups = 0

    def __getitem__(self, key: str) -> frozenset[str]:
        self.lookups += 1
        return self._data[key]

    def __iter__(self):
        return iter(self._data)

    def __len__(self) -> int:
        return len(self._data)

    def __contains__(self, key: object) -> bool:
        self.lookups += 1
        return key in self._data


def _layered_graph(layers: int) -> dict[str, frozenset[str]]:
    """One big cycle through ``layers`` modules, each pointing at the next."""
    return {f"mod.{index}": frozenset({f"mod.{(index + 1) % layers}"}) for index in range(layers)}


def test_cycles_is_linear_in_layer_count() -> None:
    """Counted work grows linearly, not exponentially, with the layer count.

    The old exhaustive DFS revisited paths combinatorially; the SCC walk visits
    each node and edge once, so doubling the layers at most doubles the work.
    """
    for layers in (6, 12):
        counter = _CountingMapping(_layered_graph(layers))
        found = cycles(counter)
        # Exactly one cycle, walking every layer once and closing back to layer 0.
        assert found == [["mod.0"] + [f"mod.{i}" for i in range(1, layers)] + ["mod.0"]], (layers, found)
    six = _CountingMapping(_layered_graph(6))
    twelve = _CountingMapping(_layered_graph(12))
    cycles(six)
    cycles(twelve)
    assert twelve.lookups <= 3 * six.lookups + 8, (six.lookups, twelve.lookups)
    assert twelve.lookups <= 64 * 12 + 1024, twelve.lookups


def test_cycles_exact_planted_two_module_path() -> None:
    """The reported path is the exact simple cycle, closed back to its start."""
    found = cycles({"a": {"b"}, "b": {"a"}})
    assert found == [["a", "b", "a"]], found


def test_canonical_cycle_fallback_keeps_a_start_pair_for_a_non_connected_component() -> None:
    """A defensive component that finds no closing edge still renders the start pair."""
    from scripts import module_graph_cycles

    assert module_graph_cycles._canonical_cycle(["b", "a"], {}) == ["a", "a"]


def test_cycles_acyclic_graph_is_empty() -> None:
    """A line graph with no back edge reports no cycles."""
    assert cycles({"a": {"b"}, "b": {"c"}, "c": set()}) == []


def test_cycles_self_loop_reports_single_node_cycle() -> None:
    """A module importing itself is a cycle of length one, closed as [m, m]."""
    assert cycles({"m": {"m"}}) == [["m", "m"]]


def test_cycles_parallel_targets_dedupe_to_one_cycle() -> None:
    """Duplicate edges are deduped so parallel targets yield one bounded cycle."""
    assert cycles({"a": {"b"}, "b": {"a"}}) == [["a", "b", "a"]]


def test_cycles_multiple_sccs_are_deterministic_and_sorted() -> None:
    """Independent SCCs each contribute one cycle, reported in sorted order."""
    found = cycles(
        {
            "a": {"b"},
            "b": {"a"},
            "x": {"y"},
            "y": {"x"},
            "z": set(),
        }
    )
    assert found == [["a", "b", "a"], ["x", "y", "x"]], found
