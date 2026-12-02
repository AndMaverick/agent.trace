# Changelog

## Unreleased
- b8243e8: durable fragment store (`store.py`), trace reconstruction (`assemble.py`), robust-z anomaly detection (`anomaly.py`), CLI `ingest` and `assemble`.
- 733000e: tests moved to unittest to match the project, typing fixes, ingest benchmark, example fragments, README section.
- 28abe75: clock skew estimated by maximum-overlap interval search (replaced a median-of-shifts estimate that barely helped in simulation), deterministic simulator, skew benchmark.

## 0.2.0 (baseline, 2026-11-19)
- fad4a1d: asyncio and thread aware tracing, blocking-path analysis, OTLP and Perfetto export, tamper-evident files.
