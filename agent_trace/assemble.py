"""Trace reconstruction from merged, possibly partial span records.

Repairs, each recorded in ``Assembly.repairs``: missing parents become synthetic spans, parent cycles are cut, spans
with no end are closed at the latest descendant end, spans with no start are dropped as unusable, and per-service
clock offsets are estimated from the rule that a synchronous child lies inside its parent.
"""
from __future__ import annotations

from collections import defaultdict
from dataclasses import dataclass, field
from typing import Any

from .model import ATTR_INPUT, ATTR_OUTPUT, Event, Span


@dataclass
class Assembly:
    spans: list[Span]
    repairs: list[dict[str, Any]] = field(default_factory=list)
    offsets: dict[str, float] = field(default_factory=dict)  # seconds added to each service's timestamps
    ids: dict[str, int] = field(default_factory=dict)  # original span id to integer id
    services: dict[int, str] = field(default_factory=dict)


def _best_point(intervals: list[tuple[float, float]], mode: str = "near") -> float:
    """The point covered by the most intervals, the point of that region nearest zero (the smallest correction that restores containment) (sweep line over interval endpoints)."""
    events = sorted([(lo, 0, 1) for lo, _ in intervals] + [(hi, 1, -1) for _, hi in intervals])
    best, depth, open_at = 0, 0, 0.0
    segments: list[tuple[float, float]] = []
    for x, _, delta in events:
        if delta == 1:
            depth += 1
            if depth > best:
                best, segments = depth, []
            if depth == best:
                open_at = x
        else:
            if depth == best:
                segments.append((open_at, x))
            depth -= 1
    lo, hi = min(segments, key=lambda s: (abs(min(max(0.0, s[0]), s[1])), s))
    return (lo + hi) / 2 if mode == "mid" else min(max(0.0, lo), hi)


def estimate_offsets(recs: dict[str, dict[str, Any]]) -> dict[str, float]:
    """Per-service clock offsets (seconds to add). A synchronous child lies inside its parent, so each cross-service edge allows an
    interval of offsets for the service whose clock is not yet known. The estimate is the point inside the most intervals (so a few
    wrong edges, from lost spans or genuinely asynchronous children, are outvoted), nearest zero among ties. The earliest-starting
    root's service is the reference. Offsets propagate outward breadth-first, in both directions along edges."""
    interval = {k: (r["start"], r["end"] if r["end"] is not None else r["start"]) for k, r in recs.items() if r["start"] is not None}
    roots = sorted((k for k, r in recs.items() if k in interval and (r["parent"] is None or r["parent"] not in interval)),
                   key=lambda k: (interval[k][0], k))
    offsets: dict[str, float] = {}
    if roots:
        offsets[recs[roots[0]]["service"]] = 0.0
    while True:
        votes: dict[str, list[tuple[float, float]]] = defaultdict(list)
        for k, r in recs.items():
            p = recs.get(r["parent"]) if r["parent"] else None
            if k not in interval or p is None or p["span"] not in interval or p["service"] == r["service"]:
                continue
            (ps, pe), (cs, ce) = interval[p["span"]], interval[k]
            if p["service"] in offsets and r["service"] not in offsets:  # child clock unknown
                po = offsets[p["service"]]
                lo, hi = ps + po - cs, pe + po - ce
                if lo <= hi:
                    votes[r["service"]].append((lo, hi))
            elif r["service"] in offsets and p["service"] not in offsets:  # parent clock unknown
                co = offsets[r["service"]]
                lo, hi = ce + co - pe, cs + co - ps
                if lo <= hi:
                    votes[p["service"]].append((lo, hi))
        fresh = {s: _best_point(v) for s, v in votes.items()}
        if not fresh:
            break
        offsets.update(fresh)
    for r in recs.values():
        offsets.setdefault(r["service"], 0.0)
    return offsets


def assemble(records: list[dict[str, Any]], *, correct_skew: bool = True) -> Assembly:
    """Build analysis-ready ``Span`` objects (integer ids, parent before child order) from merged records of one trace."""
    repairs: list[dict[str, Any]] = []
    recs = {}
    for r in records:
        if r["start"] is None:
            repairs.append({"kind": "dropped_no_start", "span": r["span"]})
            continue
        recs[r["span"]] = dict(r)
    for r in list(recs.values()):  # missing parents become synthetic spans covering their children
        p = r["parent"]
        if p is not None and p not in recs:
            orphans = [c for c in recs.values() if c["parent"] == p]
            ends = [c["end"] if c["end"] is not None else c["start"] for c in orphans]
            recs[p] = {"trace": r["trace"], "span": p, "parent": None, "service": orphans[0]["service"], "name": f"<missing {p}>",
                       "kind": "span", "start": min(c["start"] for c in orphans), "end": max(ends), "cost": 0.0, "error": None,
                       "attrs": {"synthetic": True}, "events": []}
            repairs.append({"kind": "synthetic_parent", "span": p, "children": sorted(c["span"] for c in orphans)})
    for k in sorted(recs):  # cut cycles at the member that started last
        seen, cur = [], k
        while cur is not None and cur in recs and cur not in seen:
            seen.append(cur)
            cur = recs[cur]["parent"]
        if cur is not None and cur in seen:
            cyc = seen[seen.index(cur):]
            cut = max(cyc, key=lambda s: (recs[s]["start"], s))
            recs[cut]["parent"] = None
            repairs.append({"kind": "cycle_cut", "span": cut, "cycle": sorted(cyc)})
    # self-parenting is the one-element cycle handled above; close open spans bottom-up
    kids: dict[str | None, list[str]] = defaultdict(list)
    for k, r in recs.items():
        kids[r["parent"]].append(k)

    def close(k: str) -> float:
        r = recs[k]
        child_ends = [close(c) for c in kids.get(k, [])]
        if r["end"] is None:
            r["end"] = max([r["start"], *child_ends])
            r["attrs"] = {**r["attrs"], "truncated": True}
            repairs.append({"kind": "closed_open_span", "span": k})
        return float(r["end"])

    for root in sorted(kids.get(None, [])):
        close(root)
    offsets = estimate_offsets(recs) if correct_skew else {r["service"]: 0.0 for r in recs.values()}
    order: list[str] = []
    stack = sorted(kids.get(None, []), key=lambda s: (recs[s]["start"], s), reverse=True)
    while stack:
        k = stack.pop()
        order.append(k)
        stack.extend(sorted(kids.get(k, []), key=lambda s: (recs[s]["start"], s), reverse=True))
    ids = {k: i + 1 for i, k in enumerate(order)}
    spans, services = [], {}
    for k in order:
        r, off = recs[k], offsets[recs[k]["service"]]
        s = Span(id=ids[k], parent=ids.get(r["parent"]), name=r["name"] or k, start=r["start"] + off, end=r["end"] + off, cost=float(r["cost"]),
                 error=r["error"], attrs=dict(r["attrs"]), kind=r["kind"], wall=r["start"] + off,
                 events=[Event(str(e["name"]), float(e["at"]) + off, dict(e.get("attrs") or {})) for e in r["events"]])
        s.attrs.setdefault("service", r["service"])
        spans.append(s)
        services[s.id] = r["service"]
    return Assembly(spans, repairs, {s: o for s, o in offsets.items() if o}, ids, services)


def attribute_failure(asm: Assembly) -> list[dict[str, Any]]:
    """Failure attribution: an error is the root cause when no descendant also errored. Each cause lists the chain of ancestors it propagated through."""
    by_id = {s.id: s for s in asm.spans}
    errored = {s.id for s in asm.spans if s.error}
    causes = []
    for s in asm.spans:
        if s.id not in errored:
            continue
        has_failed_child = any(c.parent == s.id and c.id in errored for c in asm.spans)
        if has_failed_child:
            continue
        chain, propagated, cur = [], [], s.parent
        while cur is not None:
            chain.append(by_id[cur].name)
            if cur in errored:
                propagated.append(by_id[cur].name)
            cur = by_id[cur].parent
        causes.append({"span": s.name, "service": asm.services[s.id], "error": s.error, "ancestors": chain, "propagated_to": propagated})
    return causes


def token_accounting(asm: Assembly) -> dict[str, dict[str, float]]:
    """Input/output tokens, cost and span time per service, counting each LLM span once."""
    out: dict[str, dict[str, float]] = defaultdict(lambda: {"input_tokens": 0, "output_tokens": 0, "cost": 0.0, "llm_calls": 0})
    for s in asm.spans:
        row = out[asm.services[s.id]]
        row["cost"] += s.cost
        if s.kind == "llm":
            row["llm_calls"] += 1
            row["input_tokens"] += int(s.attrs.get(ATTR_INPUT, 0))
            row["output_tokens"] += int(s.attrs.get(ATTR_OUTPUT, 0))
    return {k: dict(v) for k, v in sorted(out.items())}
