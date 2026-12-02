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
- A final documentation commit (STATUS, CHANGELOG, this file) follows; its hash is in `git log`.

## 2. Defects and corrections
No defects were found in the baseline code. Two mistakes in the new code were caught during development: a dictionary mutated during iteration in `assemble` (found by `test_assemble_repairs_orphans_cycles_open_spans`, fixed before the first commit), and a median-of-shifts skew estimator that measured poorly in the simulator benchmark (committed in b8243e8, replaced in 28abe75, see section 3). Neither existed in a released version.

## 3. Architectural decisions and tradeoffs
- Fragments, not spans, are the unit of storage (`store.SpanStore.ingest`). Immutable rows keyed by a content hash make redelivery a no-op. The fold (`store.merge`) is commutative and idempotent, so arrival order cannot change the result. The cost is that conflicting writers are resolved silently by a fixed rule.
- Per-thread SQLite connections in WAL with `BEGIN IMMEDIATE` batches: a batch is all or nothing. `synchronous=FULL` is the default, NORMAL is offered because it measured about 2 to 4 times faster here.
- Reconstruction is a pipeline of recorded repairs (`assemble.assemble`): drop spans with no start, synthesize missing parents, cut parent cycles at the latest-starting member, close open spans at the latest descendant end. Every repair is returned in `Assembly.repairs` so nothing is changed silently.
- Clock skew (`assemble.estimate_offsets`, `_best_point`): each cross-service edge gives an interval of offsets that would restore containment. A sweep line finds the point inside the most intervals, which tolerates wrong edges, and takes the one nearest zero. The first version used the median of minimal shifts, which was dominated by zero votes and cut mean clock error only from 0.752 s to 0.695 s in simulation. Taking the middle of the feasible region was also tried and was worse than nearest-zero.
- Anomalies (`anomaly.detect`): robust z-score from median and MAD with the Iglewicz and Hoaglin 0.6745 constant and 3.5 cutoff, with a mean absolute deviation fallback when MAD is zero. Chosen over mean and standard deviation because latency is heavy tailed and the outliers would inflate their own yardstick.

## 4. Distinctive subsystems and their tests (tests/test_store.py)
- Durable concurrent ingestion: `store.SpanStore`. `test_concurrent_writers_lose_nothing` (8 threads), `test_sigkill_mid_ingest_keeps_only_whole_batches` (child process killed with SIGKILL, every acknowledged batch survives, no partial batch), `test_bad_fragment_rejects_whole_batch`.
- Order independence: `test_merge_is_order_independent_and_idempotent`, `test_random_corruption_never_crashes_and_is_order_independent` (40 seeded random corrupt traces with missing parents, cycles, self parents).
- Reconstruction: `assemble.assemble`, `test_assemble_repairs_orphans_cycles_open_spans`, `test_clock_skew_estimated_and_corrected`.
- Failure attribution and accounting: `assemble.attribute_failure`, `assemble.token_accounting`, `test_failure_attribution_and_tokens`.
- Anomaly detection: `anomaly.detect`, `test_anomaly_robust_z`.
- Simulator with ground truth: `simulate.simulate`, `test_simulator_is_deterministic_and_skew_correction_helps`.

## 5. Unresolved challenges kept on purpose
- Skew that never violates containment is invisible to the estimator, and asynchronous children violate its premise.
- No retention, compaction or schema migration for the store. Reading a trace folds all of its fragments in memory.
- Silent resolution of conflicting fragments. Reporting conflicts would be more honest and is not built.
- Durability was tested against process kill only.
- Anomaly detection ignores span attributes (for example prompt size), so a slow call with a huge prompt is flagged like any other.

## 6. Reproduction
```
python -m unittest discover -s tests -t .        # 59 tests, OK
python -m coverage run -m pytest -q && python -m coverage report
PYTHONPATH=. python bench/bench_store.py          # results in bench/results.txt
PYTHONPATH=. python bench/bench_skew.py           # results in bench/results_skew.txt
python -m agent_trace ingest /tmp/x.db examples/fragments.jsonl && python -m agent_trace assemble /tmp/x.db
```
Results obtained are in STATUS.md. The example reports one synthetic parent, a 4.0 s clock offset for service `worker`, a three-span critical path, one failure with its ancestors, and 900 input and 120 output tokens for `worker`.

## 7. Evaluation and training uses supported by the code
- `simulate` plus `assemble` give a scored benchmark for reconstruction: ground truth offsets and lost spans are known.
- Failure attribution and per-service token and cost accounting over merged multi-process agent runs.
- Robust latency outlier labels per span name, usable as weak labels for anomaly models.
- Deterministic fragment streams with fixed seeds for regression tests of any trace pipeline.
