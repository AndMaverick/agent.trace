"""Anomalous span durations with an explicit method: robust z-score from the median and the median absolute deviation.

For each span name with at least ``min_samples`` observations, ``z = 0.6745 * (x - median) / MAD`` (Iglewicz and Hoaglin).
The 0.6745 factor makes MAD comparable to a standard deviation for normal data. Values with ``|z| > threshold`` (default
3.5, the authors' suggested cutoff) are flagged. When MAD is zero (more than half the samples identical) the mean
absolute deviation is used instead, scaled by 1.253314 (Iglewicz and Hoaglin's fallback). Only slow outliers are
reported by default, since a fast outlier is rarely an operational problem.
"""
from __future__ import annotations

import statistics
from collections import defaultdict
from dataclasses import dataclass

from .model import Span


@dataclass(frozen=True)
class Anomaly:
    name: str
    span_id: int
    duration: float
    median: float
    z: float


def robust_z(values: list[float]) -> list[float]:
    med = statistics.median(values)
    mad = statistics.median([abs(v - med) for v in values])
    if mad > 0:
        return [0.6745 * (v - med) / mad for v in values]
    mean_ad = sum(abs(v - med) for v in values) / len(values)
    if mean_ad == 0:
        return [0.0 for _ in values]
    return [(v - med) / (1.253314 * mean_ad) for v in values]


def detect(spans: list[Span], *, threshold: float = 3.5, min_samples: int = 8, slow_only: bool = True) -> list[Anomaly]:
    if threshold <= 0 or min_samples < 3:
        raise ValueError("threshold must be positive and min_samples at least 3")
    groups: dict[str, list[Span]] = defaultdict(list)
    for s in spans:
        if s.end is not None:
            groups[s.name].append(s)
    found = []
    for name, group in sorted(groups.items()):
        if len(group) < min_samples:
            continue
        durations = [s.duration for s in group]
        med = statistics.median(durations)
        for s, z in zip(group, robust_z(durations), strict=True):
            if abs(z) > threshold and (z > 0 or not slow_only):
                found.append(Anomaly(name, s.id, s.duration, med, z))
    return sorted(found, key=lambda a: -abs(a.z))
