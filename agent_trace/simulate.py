"""Deterministic multi-service trace simulator with known ground truth, for testing reconstruction.

``simulate(seed, ...)`` builds a random span tree whose children lie inside their parents, assigns spans to services,
applies a hidden per-service clock offset, splits every span into a start fragment and an end fragment, and then loses some
end fragments and some whole spans. It returns the fragments plus the truth, so reconstruction can be scored.
"""
from __future__ import annotations

import random
from dataclasses import dataclass
from typing import Any


@dataclass
class Simulated:
    fragments: list[dict[str, Any]]
    offsets: dict[str, float]  # hidden skew: service clock reading minus true time
    true_spans: dict[str, tuple[float, float, str | None, str]]  # id -> (start, end, parent, service)
    lost_spans: set[str]
    lost_ends: set[str]


def simulate(seed: int, *, spans: int = 40, services: int = 3, max_skew: float = 2.0, end_loss: float = 0.1,
             span_loss: float = 0.05, trace: str = "sim") -> Simulated:
    rng = random.Random(seed)
    names = [f"svc{i}" for i in range(services)]
    offsets = {n: (0.0 if i == 0 else rng.uniform(-max_skew, max_skew)) for i, n in enumerate(names)}
    true: dict[str, tuple[float, float, str | None, str]] = {"0": (0.0, 100.0, None, names[0])}
    for i in range(1, spans):
        parent = str(rng.randrange(0, i))
        ps, pe, _grand, psvc = true[parent]
        width = (pe - ps) * rng.uniform(0.2, 0.9)
        start = ps + rng.uniform(0, (pe - ps) - width)
        svc = psvc if rng.random() < 0.4 else rng.choice(names)
        true[str(i)] = (start, start + width, parent, svc)
    lost_spans = {k for k in true if k != "0" and rng.random() < span_loss}
    lost_ends = {k for k in true if k not in lost_spans and rng.random() < end_loss}
    frags: list[dict[str, Any]] = []
    for k, (s, e, par, svc) in true.items():
        if k in lost_spans:
            continue
        off = offsets[svc]
        frags.append({"trace": trace, "span": k, "parent": par, "service": svc, "name": f"op{int(k) % 6}", "start": s + off})
        if k not in lost_ends:
            frags.append({"trace": trace, "span": k, "end": e + off})
    rng.shuffle(frags)
    return Simulated(frags, offsets, true, lost_spans, lost_ends)
