"""Linear O(V+E) Tarjan SCC cycle detection for module dependency graphs.

Reports one canonical simple cycle per cyclic SCC.
"""

from __future__ import annotations

from collections import deque
from collections.abc import Iterable, Iterator, Mapping


def _tarjan_scc(
    adjacency: dict[str, list[str]],
) -> list[list[str]]:
    """Tarjan SCC traversal; returns cyclic SCCs only (multi-member or self-edge)."""
    index_of: dict[str, int] = {}
    lowlink: dict[str, int] = {}
    on_stack: set[str] = set()
    tarjan_stack: list[str] = []
    counter = 0
    cyclic: list[list[str]] = []

    for seed in sorted(adjacency):
        if seed in index_of:
            continue
        index_of[seed] = lowlink[seed] = counter
        counter += 1
        tarjan_stack.append(seed)
        on_stack.add(seed)
        work: list[tuple[str, Iterator[str]]] = [(seed, iter(adjacency[seed]))]
        while work:
            node, neighbors = work[-1]
            descended = False
            for nxt in neighbors:
                if nxt not in index_of:
                    index_of[nxt] = lowlink[nxt] = counter
                    counter += 1
                    tarjan_stack.append(nxt)
                    on_stack.add(nxt)
                    work.append((nxt, iter(adjacency[nxt])))
                    descended = True
                    break
                if nxt in on_stack:
                    lowlink[node] = min(lowlink[node], index_of[nxt])
            if descended:
                continue
            work.pop()
            if work:
                parent = work[-1][0]
                lowlink[parent] = min(lowlink[parent], lowlink[node])
            if lowlink[node] == index_of[node]:
                component: list[str] = []
                while True:
                    member = tarjan_stack.pop()
                    on_stack.discard(member)
                    component.append(member)
                    if member == node:
                        break
                if _is_cyclic(component, adjacency):
                    cyclic.append(component)
    return cyclic


def cycles(modules: Mapping[str, Iterable[str]]) -> list[list[str]]:
    """One canonical simple cycle per cyclic SCC, in linear O(V+E) time.

    Targets are deduped and only edges between known modules are followed.
    """
    adjacency = {
        name: sorted({target for target in targets if target in modules}) for name, targets in modules.items()
    }
    found = [_canonical_cycle(component, adjacency) for component in _tarjan_scc(adjacency)]
    found.sort(key=lambda cycle: (cycle[0], cycle))
    return found


def _is_cyclic(component: list[str], adjacency: dict[str, list[str]]) -> bool:
    """An SCC is cyclic when it has several members or a self-edge."""
    if len(component) > 1:
        return True
    node = component[0]
    return node in adjacency.get(node, ())


def _canonical_cycle(component: list[str], adjacency: dict[str, list[str]]) -> list[str]:
    """The shortest simple cycle through the smallest member of ``component``."""
    start = min(component)
    component_set = set(component)
    parent: dict[str, str | None] = {start: None}
    queue = deque([start])
    while queue:
        u = queue.popleft()
        for v in sorted(adjacency.get(u, ())):
            if v not in component_set:
                continue
            if v == start:
                path: list[str] = []
                cursor: str | None = u
                while cursor is not None:
                    path.append(cursor)
                    cursor = parent[cursor]
                path.reverse()
                return path + [start]
            if v not in parent:
                parent[v] = u
                queue.append(v)
    # An SCC is strongly connected, so a cycle always exists; keep the path
    # well typed even if the walk above somehow found nothing.
    return [start, start]
