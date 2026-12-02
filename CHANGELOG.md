# Changelog

## Unreleased
- b8243e8: durable fragment store (`store.py`), trace reconstruction (`assemble.py`), robust-z anomaly detection (`anomaly.py`), CLI `ingest` and `assemble`.
- 733000e: tests moved to unittest to match the project, typing fixes, ingest benchmark, example fragments, README section.
- 28abe75: clock skew estimated by maximum-overlap interval search (replaced a median-of-shifts estimate that barely helped in simulation), deterministic simulator, skew benchmark.
- 37f7b0e: store schema versioning (`PRAGMA user_version`, `ingested` column), upgrade test from the a4a98d1 schema.
- 1ad7404: `causal.py`, causal graph with handoff, retry and call edges, critical path and per-edge latency attribution, benchmark against simulator ground truth.
- b90f866: `replay.py`, deterministic replay with divergence detection.
- 9f9cbcb: `SpanStore.compact` and `expire`, multi-process writer test with one writer killed.
- a78a8b0: CLI `assemble` reports causal attribution.
- a4a98d1: STATUS, CHANGELOG, docs/EVOLUTION for the first round of work.

## 0.2.0 (baseline, 2026-11-19)
- fad4a1d: asyncio and thread aware tracing, blocking-path analysis, OTLP and Perfetto export, tamper-evident files.
