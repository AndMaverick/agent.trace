# Evolution of agent.trace

## 1. History
Baseline (from `git log`):
- 7eb0fb8 to 4447255, 2026-11-08: initial package, tests, README.
- fad4a1d, 2026-11-19: 0.2.0, asyncio and thread aware tracing, blocking path, OTLP and Perfetto export, tamper-evident files.
- 69a10a1 to ca3e235, 2026-11-20: README editorial passes (last baseline commit ca3e235).

New work, 2026-12-02:
- b8243e8: store, assemble, anomaly, CLI.
- 733000e: unittest conversion, typing, benchmark, example, README.
- 28abe75: skew estimator rewrite, simulator, skew benchmark.
- a4a98d1: STATUS, CHANGELOG, this file.
- 37f7b0e: schema versioning and upgrade test. 1ad7404: causal graph and critical path. b90f866: deterministic replay. 9f9cbcb: compaction, expiry and multi-process test. a78a8b0: CLI causal output.
- A final documentation commit follows; its hash is in `git log`.

## 2. Defects and corrections
No defects were found in the baseline code. Two mistakes in the new code were caught during development: a dictionary mutated during iteration in `assemble` (found by `test_assemble_repairs_orphans_cycles_open_spans`, fixed before the first commit), and a median-of-shifts skew estimator that measured poorly in the simulator benchmark (committed in b8243e8, replaced in 28abe75, see section 3). Neither existed in a released version.

Later in the same session, one more implementation defect in my own new code was caught by a hand-computed test case: in `causal.critical_path` an edge was first labelled with the wrong end's kind (a handoff reported as a sequence). It was fixed before commit 1ad7404, so it is not in history.

## 3. Architectural decisions and tradeoffs
- Fragments, not spans, are the unit of storage (`store.SpanStore.ingest`). Immutable rows keyed by a content hash make redelivery a no-op. The fold (`store.merge`) is commutative and idempotent, so arrival order cannot change the result. The cost is that conflicting writers are resolved silently by a fixed rule.
- Per-thread SQLite connections in WAL with `BEGIN IMMEDIATE` batches: a batch is all or nothing. `synchronous=FULL` is the default, NORMAL is offered because it measured about 2 to 4 times faster here.
- Reconstruction is a pipeline of recorded repairs (`assemble.assemble`): drop spans with no start, synthesize missing parents, cut parent cycles at the latest-starting member, close open spans at the latest descendant end. Every repair is returned in `Assembly.repairs` so nothing is changed silently.
- Clock skew (`assemble.estimate_offsets`, `_best_point`): each cross-service edge gives an interval of offsets that would restore containment. A sweep line finds the point inside the most intervals, which tolerates wrong edges, and takes the one nearest zero. The first version used the median of minimal shifts, which was dominated by zero votes and cut mean clock error only from 0.752 s to 0.695 s in simulation. Taking the middle of the feasible region was also tried and was worse than nearest-zero.
- Anomalies (`anomaly.detect`): robust z-score from median and MAD with the Iglewicz and Hoaglin 0.6745 constant and 3.5 cutoff, with a mean absolute deviation fallback when MAD is zero. Chosen over mean and standard deviation because latency is heavy tailed and the outliers would inflate their own yardstick.

- Schema versioning (`store._migrate`): `PRAGMA user_version`, upgrade inside one `BEGIN IMMEDIATE` transaction that rechecks the version, so concurrent opens upgrade once. A newer database raises `SchemaError`. Version 1 adds `ingested` for retention. Old rows get 0.
- Causal path (`causal.critical_path`): walk backward from the root end, at each level take the latest-finishing child, then its predecessor (explicit handoff or retry if present, else the latest-ending earlier sibling). Explicit edges across subtrees are projected onto the children of the lowest common ancestor. Every second is attributed exactly once, to a span or to a wait on an edge. Parallel siblings that finish earlier are off the path by construction.
- Replay (`replay.Recording`): per-agent ordered call scripts, a stub executor that raises `Divergence` on the first mismatch, and `finish` for recorded calls never made. Recorded failures replay as `RecordedError` so retry code takes the same branch.
- Compaction folds each span's fragments into one using the same idempotent merge, so it cannot change the merged view.

## 4. Distinctive subsystems and their tests (tests/test_store.py)
- Durable concurrent ingestion: `store.SpanStore`. `test_concurrent_writers_lose_nothing` (8 threads), `test_sigkill_mid_ingest_keeps_only_whole_batches` (child process killed with SIGKILL, every acknowledged batch survives, no partial batch), `test_bad_fragment_rejects_whole_batch`.
- Order independence: `test_merge_is_order_independent_and_idempotent`, `test_random_corruption_never_crashes_and_is_order_independent` (40 seeded random corrupt traces with missing parents, cycles, self parents).
- Reconstruction: `assemble.assemble`, `test_assemble_repairs_orphans_cycles_open_spans`, `test_clock_skew_estimated_and_corrected`.
- Failure attribution and accounting: `assemble.attribute_failure`, `assemble.token_accounting`, `test_failure_attribution_and_tokens`.
- Anomaly detection: `anomaly.detect`, `test_anomaly_robust_z`.
- Schema upgrade: `store._migrate`, `test_upgrade_from_shipped_v0_schema`, `test_upgrade_is_idempotent_and_newer_schema_is_refused`, `test_concurrent_open_of_old_database_upgrades_once`.
- Multi-process durability: `test_multi_process_writers_one_sigkilled` (4 processes, one killed, survivors lose nothing, killed writer leaves whole batches only). Compaction and expiry: `test_compact_keeps_merged_view_and_expire_removes_old_traces`.
- Causal graph: `causal.critical_path`, `causal.describe`, tests/test_causal.py (known-answer handoff and retry cases, time conservation on noisy simulated traces, recovery against noise-free ground truth).
- Replay: `replay.Recording`, `replay.check`, tests/test_replay.py (faithful replay with retry, changed input, extra and missing calls, arrival-order independence).
- Simulator with ground truth: `simulate.simulate`, `test_simulator_is_deterministic_and_skew_correction_helps`.

## 5. Unresolved challenges kept on purpose
- Skew that never violates containment is invisible to the estimator, and asynchronous children violate its premise.
- No retention, compaction or schema migration for the store. Reading a trace folds all of its fragments in memory.
- Silent resolution of conflicting fragments. Reporting conflicts would be more honest and is not built.
- Durability was tested against process kill only. Compaction and expiry are manual.
- Replay compares recorded inputs and outputs only. It does not model nondeterminism inside the code under test, concurrent agents interleaving, or recorded timing. The tracer does not emit `replay.*`, `follows_from` or `retry_of` attributes itself.
- Critical path wait attribution on a retry or handoff assumes the predecessor ended before the successor started. Overlap is clipped to zero wait.
- Anomaly detection ignores span attributes (for example prompt size), so a slow call with a huge prompt is flagged like any other.

## 6. Reproduction
```
python -m unittest discover -s tests -t .        # 73 tests, OK
python -m coverage run -m pytest -q && python -m coverage report
PYTHONPATH=. python bench/bench_store.py          # results in bench/results.txt
PYTHONPATH=. python bench/bench_skew.py           # results in bench/results_skew.txt
PYTHONPATH=. python bench/bench_causal.py         # results in bench/results_causal.txt
python -m agent_trace ingest /tmp/x.db examples/fragments.jsonl && python -m agent_trace assemble /tmp/x.db
```
Results obtained are in STATUS.md. The example reports one synthetic parent, a 4.0 s clock offset for service `worker`, a three-span critical path, one failure with its ancestors, and 900 input and 120 output tokens for `worker`.

## 7. Evaluation and training uses supported by the code
- `simulate` plus `assemble` give a scored benchmark for reconstruction: ground truth offsets and lost spans are known.
- Failure attribution and per-service token and cost accounting over merged multi-process agent runs.
- Robust latency outlier labels per span name, usable as weak labels for anomaly models.
- Replay of recorded agent runs against a changed agent or prompt, with divergence reports, as a regression check.
- Critical path and edge wait attribution of handoffs and retries, scored against simulator truth.
- Deterministic fragment streams with fixed seeds for regression tests of any trace pipeline.
