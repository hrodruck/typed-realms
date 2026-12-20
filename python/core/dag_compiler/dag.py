"""Deterministic causal-graph helpers: cycles, transitive closure, topological order."""

from __future__ import annotations

from collections import defaultdict, deque
from typing import Iterable, Mapping, Sequence


def _adjacency(edges: Sequence[Mapping[str, str]]) -> dict[str, list[str]]:
    graph: dict[str, list[str]] = defaultdict(list)
    seen: set[tuple[str, str]] = set()
    for edge in edges:
        src = str(edge.get("from") or "").strip()
        dst = str(edge.get("to") or "").strip()
        if not src or not dst or src == dst:
            continue
        pair = (src, dst)
        if pair in seen:
            continue
        seen.add(pair)
        graph[src].append(dst)
        graph.setdefault(dst, [])
    return graph


def find_cycles(edges: Sequence[Mapping[str, str]]) -> list[list[str]]:
    """Return simple cycles as node lists. Empty when the graph is a DAG."""
    graph = _adjacency(edges)
    cycles: list[list[str]] = []
    visiting: set[str] = set()
    visited: set[str] = set()
    stack: list[str] = []

    def walk(node: str) -> None:
        visiting.add(node)
        stack.append(node)
        for nxt in graph.get(node, []):
            if nxt in visiting:
                start = stack.index(nxt)
                cycle = stack[start:] + [nxt]
                if cycle not in cycles:
                    cycles.append(cycle)
                continue
            if nxt not in visited:
                walk(nxt)
        stack.pop()
        visiting.remove(node)
        visited.add(node)

    for node in list(graph):
        if node not in visited:
            walk(node)
    return cycles


def expand_causal(seeds: Iterable[str], edges: Sequence[Mapping[str, str]]) -> list[str]:
    """Transitive closure of outgoing causal_edges from the seed keys."""
    graph = _adjacency(edges)
    ordered: list[str] = []
    seen: set[str] = set()
    queue = deque(str(s) for s in seeds if str(s))
    while queue:
        node = queue.popleft()
        if node in seen:
            continue
        seen.add(node)
        ordered.append(node)
        for nxt in graph.get(node, []):
            if nxt not in seen:
                queue.append(nxt)
    return ordered


def blast_radius(rule: str, edges: Sequence[Mapping[str, str]]) -> int:
    """How many other rules sit in this rule's outgoing causal closure."""
    closed = expand_causal([rule], edges)
    return max(0, len(closed) - 1)


def topological_order(
    keys: Iterable[str],
    edges: Sequence[Mapping[str, str]],
    author_order: Sequence[str],
) -> list[str]:
    """Kahn sort of `keys`. Ties and cycles fall back to author order."""
    wanted = [k for k in author_order if k in set(keys)]
    extra = [k for k in keys if k not in wanted]
    nodes = wanted + extra
    if not nodes:
        return []
    node_set = set(nodes)
    graph = _adjacency(edges)
    indegree = {node: 0 for node in nodes}
    outgoing: dict[str, list[str]] = {node: [] for node in nodes}
    for src, dests in graph.items():
        if src not in node_set:
            continue
        for dst in dests:
            if dst not in node_set:
                continue
            outgoing[src].append(dst)
            indegree[dst] += 1

    rank = {name: i for i, name in enumerate(nodes)}
    ready = sorted((n for n in nodes if indegree[n] == 0), key=lambda n: rank[n])
    ordered: list[str] = []
    while ready:
        node = ready.pop(0)
        ordered.append(node)
        for dst in outgoing[node]:
            indegree[dst] -= 1
            if indegree[dst] == 0:
                ready.append(dst)
                ready.sort(key=lambda n: rank[n])
    if len(ordered) != len(nodes):
        # Cycle among the selected keys: keep author order.
        return nodes
    return ordered
