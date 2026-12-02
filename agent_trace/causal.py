"""Causal execution graph across agents and the critical path through it, with per-edge latency attribution.

Edges between spans:
* ``call``: parent to child (the dispatch latency is the time from the parent's start, or the previous step, to the child's start).
* ``sequence``: an implicit dependency between siblings, the latest-ending earlier sibling.
* ``handoff``: explicit, from the ``follows_from`` attribute (original span ids) on the successor.
* ``retry``: explicit, from the ``retry_of`` attribute.
An explicit edge between spans in different subtrees is projected onto the children of their lowest common ancestor.

The critical path walks backward from the end of the root. Within a span it picks the child that finishes last, then that
child's predecessor, and so on, recursing into each chosen child. Every second of the root's duration is attributed exactly once,
either to a span (its own time on the path) or to an edge (the wait between two steps).
"""
from __future__ import annotations

from collections import defaultdict
from dataclasses import dataclass, field
from typing import Any

from .assemble import Assembly
from .model import Span

EPS = 1e-9


@dataclass
class Edge:
    src: int | None  # None for a dispatch edge's head, kept for symmetry
    dst: int
    kind: str
    latency: float


@dataclass
class CriticalPath:
    total: float
    spans: dict[int, float] = field(default_factory=dict)  # span id -> own time on the path
    edges: list[Edge] = field(default_factory=list)  # waits on the path
    order: list[int] = field(default_factory=list)  # span ids in execution order

    def edge_latency(self) -> dict[str, float]:
        out: dict[str, float] = defaultdict(float)
        for e in self.edges:
            out[e.kind] += e.latency
        return dict(out)


def _explicit(asm: Assembly) -> dict[int, list[tuple[int, str]]]:
    """successor id -> [(predecessor id, kind)] from follows_from and retry_of attributes (unknown ids are ignored)."""
    out: dict[int, list[tuple[int, str]]] = defaultdict(list)
    for s in asm.spans:
        refs = s.attrs.get("follows_from") or []
        if isinstance(refs, str):
            refs = [refs]
        for ref in refs:
            if str(ref) in asm.ids:
                out[s.id].append((asm.ids[str(ref)], "handoff"))
        retry = s.attrs.get("retry_of")
        if retry is not None and str(retry) in asm.ids:
            out[s.id].append((asm.ids[str(retry)], "retry"))
    return out


def critical_path(asm: Assembly) -> CriticalPath:
    kids: dict[int | None, list[Span]] = defaultdict(list)
    for s in asm.spans:
        kids[s.parent].append(s)
    parent = {s.id: s.parent for s in asm.spans}

    def ancestors(i: int) -> list[int]:
        chain = [i]
        while parent[chain[-1]] is not None:
            chain.append(parent[chain[-1]])  # type: ignore[arg-type]
        return chain

    # project explicit edges to sibling level
    preds: dict[int, list[tuple[int, str]]] = defaultdict(list)
    for succ, plist in _explicit(asm).items():
        for pred, kind in plist:
            a, b = ancestors(pred), ancestors(succ)
            common = set(a) & set(b)
            if pred == succ or pred in b or succ in a:
                continue  # an ancestor relationship is a call, not a handoff
            pa = next((x for x in a if parent[x] in common or parent[x] is None and None not in common), None)
            sb = next((x for x in b if parent[x] in common or parent[x] is None and None not in common), None)
            if pa is not None and sb is not None and parent[pa] == parent[sb] and pa != sb:
                preds[sb].append((pa, kind))
    roots = kids.get(None, [])
    if not roots:
        return CriticalPath(0.0)
    root = max(roots, key=lambda s: (s.duration, -s.id))
    result = CriticalPath(root.duration)

    def walk(span: Span, t: float) -> None:
        children = kids.get(span.id, [])
        cur, first = t, True
        steps: list[tuple[Span, str]] = []
        allowed: list[tuple[int, str]] | None = None
        while True:
            pool = [c for c in children if c.end is not None and c.end <= cur + EPS and c.start < cur - EPS]
            if allowed is not None:
                restricted = [c for c in pool if any(c.id == p for p, _ in allowed)]
                pool = restricted or pool
            if not pool:
                break
            c = max(pool, key=lambda x: (x.end, x.start, -x.id))
            kind = "sequence"
            if allowed is not None:
                kind = next((k for p, k in allowed if p == c.id), "sequence")
            steps.append((c, kind))
            if first:
                result.spans[span.id] = result.spans.get(span.id, 0.0) + max(0.0, cur - float(c.end or 0))
                first = False
            else:
                prev = steps[-2][0]
                result.edges.append(Edge(c.id, prev.id, kind, max(0.0, prev.start - float(c.end or 0))))
            allowed = preds.get(c.id)
            cur = c.start
            children = [x for x in children if x is not c]
        if not steps:
            result.spans[span.id] = result.spans.get(span.id, 0.0) + max(0.0, t - span.start)
            result.order.append(span.id)
            return
        result.edges.append(Edge(span.id, steps[-1][0].id, "call", max(0.0, steps[-1][0].start - span.start)))
        result.order.append(span.id)
        for c, _ in reversed(steps):
            walk(c, float(c.end or c.start))

    walk(root, float(root.end or root.start))
    return result


def describe(asm: Assembly, cp: CriticalPath) -> dict[str, Any]:
    """Plain summary: time by span name and by service, and wait by edge kind. The parts add up to the root duration."""
    by_name: dict[str, float] = defaultdict(float)
    by_service: dict[str, float] = defaultdict(float)
    names = {s.id: s.name for s in asm.spans}
    for i, d in cp.spans.items():
        by_name[names[i]] += d
        by_service[asm.services[i]] += d
    return {"total": cp.total, "by_name": dict(by_name), "by_service": dict(by_service), "edge_wait": cp.edge_latency(),
            "attributed": sum(cp.spans.values()) + sum(e.latency for e in cp.edges)}
