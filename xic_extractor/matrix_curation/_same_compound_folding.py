"""Folding paths from derivative ions to candidate representative roots."""

from __future__ import annotations

from collections import defaultdict
from collections.abc import Callable, Mapping, Sequence


def folding_edges(
    outcomes: Mapping[tuple[int, int], Mapping[str, str]],
) -> dict[tuple[int, int], tuple[str, ...]]:
    edges: dict[tuple[int, int], tuple[str, ...]] = {}
    for pair, pair_outcomes in outcomes.items():
        folding = tuple(
            sorted(key for key, value in pair_outcomes.items() if value == "collapse")
        )
        if folding:
            edges[pair] = folding
    return edges


def folding_paths(
    feature_count: int,
    mz: Sequence[float],
    edges: Mapping[tuple[int, int], tuple[str, ...]],
    direct_consistent: Callable[[int, int], bool],
) -> tuple[dict[int, set[int]], dict[int, int], dict[int, set[int]], set[int]]:
    parents: dict[int, set[int]] = defaultdict(set)
    children: dict[int, set[int]] = defaultdict(set)
    for light, heavy in edges:
        parents[heavy].add(light)
        children[light].add(heavy)
    roots = {index for index in range(feature_count) if not parents.get(index)}
    reached_from: dict[int, set[int]] = defaultdict(set)
    for root in roots:
        stack = [root]
        seen = {root}
        while stack:
            for child in children.get(stack.pop(), ()):
                if child not in seen:
                    seen.add(child)
                    stack.append(child)
                    reached_from[child].add(root)
    representative: dict[int, int] = {}
    ambiguous_roots: dict[int, set[int]] = {}
    for heavy in parents:
        coeluting_roots = set()
        for root in reached_from[heavy]:
            if direct_consistent(root, heavy):
                coeluting_roots.add(root)
        if len(coeluting_roots) == 1:
            representative[heavy] = next(iter(coeluting_roots))
        else:
            ambiguous_roots[heavy] = coeluting_roots or reached_from[heavy]

    uncertain_paths: set[int] = set()
    for index in sorted(parents, key=lambda index: mz[index]):
        if index in ambiguous_roots or any(
            parent in uncertain_paths
            or len(edges[(parent, index)]) > 1
            or "M+2_unassigned" in edges[(parent, index)]
            for parent in parents[index]
        ):
            uncertain_paths.add(index)
    return parents, representative, ambiguous_roots, uncertain_paths
