# STATUS

Measured on 2026-12-02 in a container with 2 shared CPUs. Load average at the start of the final run: 1.55, 0.87, 0.35.

## Size
- Application source (`git ls-files 'agent_trace/*.py'`): 1691 physical lines, 1431 non-blank.
- Test source (`git ls-files 'tests/*.py'`): 1036 physical lines, 869 non-blank.
- New in this round: `store.py` 247, `assemble.py` 177, `causal.py` 142, `replay.py` 89, `anomaly.py` 54, `simulate.py` 47 lines, plus a CLI extension and tests in `test_store.py`, `test_causal.py`, `test_replay.py`.

## Tests
- 73 tests, 73 passed, 0 failed, 1.68 s under `python -m unittest discover -s tests -t .` (load average 1.19 at the end). The 48 original tests (verified by running the suite at ca3e235) are included and unchanged. `python -m coverage run -m pytest -q` also gives 73 passed.
- Coverage (line, coverage 7.18.0): 98 percent total. `store.py` 92, `assemble.py` 100, `causal.py` 98, `replay.py` 96, `anomaly.py` 97, `simulate.py` 100, `cli.py` 94. Child processes of the kill tests are not traced.
- `ruff check .` and `mypy` pass.
- The single-writer SIGKILL test and the multi-process test (4 processes, one killed) were each repeated in isolation 3 to 5 times, all passed.
- The schema upgrade test opens a fixture database written by the store code at commit a4a98d1 (`tests/fixtures/schema_v0_a4a98d1.db`).

## Benchmarks (`bench/bench_store.py`, `bench/results.txt`, load 0.87 at start)
Ingest of 25-fragment batches from N threads, then read and merge, then assemble. SQLite WAL.
- synchronous=FULL, 1 thread, 2000 fragments: 27,339 fragments/s. 4 threads, 8000: 27,613/s.
- synchronous=NORMAL, 1 thread: 112,010/s. 4 threads: 73,711/s.
- Read and merge of 8000 fragments: 56 to 80 ms. Assembly of the same trace: 35 to 51 ms.

Skew recovery against simulator ground truth (`bench/bench_skew.py`, `bench/results_skew.txt`): 200 seeds, 60 spans, 4 services, hidden skew up to 2.0 s, 10 percent of end fragments and 5 percent of spans lost. Parent/child containment violations per trace fell from 5.87 to 2.69. Mean absolute clock error fell from 0.752 s to 0.443 s.

Critical path (`bench/bench_causal.py`, `bench/results_causal.txt`): over 200 simulated traces the time attributed to spans and edges equals the root duration (largest error 1.4e-14 s on noise-free traces). Under hidden skew and 10 percent end-fragment and 5 percent span loss the critical path span set overlaps the noise-free one with Jaccard mean 0.713, median 0.938.

## Not run
- Replay was tested on hand-built recordings and a shuffled-fragment recording, not on traces from a real agent framework.
- No test of OS-level power loss (only process kill). SQLite durability under power loss was not exercised.
- No benchmark above 8000 fragments, no run on a loaded multi-core host.
- An alternative skew estimator that takes the middle of the feasible region was tried and measured worse (error 0.658 s against 0.443 s), so it is not the default.

## Known limitations
- Skew estimation only uses the rule that a synchronous child lies inside its parent. It gives the smallest correction that restores containment, so it cannot recover skew that never violates containment, and asynchronous children (fire and forget, queues) can mislead it. Residual violations remain (2.69 per trace in the simulation).
- Fragments with the same span id but conflicting values resolve deterministically (minimum by canonical JSON, minimum start, maximum end, maximum cost), which hides genuine conflicts rather than reporting them.
- A span fragment set with no start fragment is dropped and reported, not guessed.
- Compaction (`SpanStore.compact`) and expiry (`SpanStore.expire`) exist but are manual, not scheduled. Rows written before schema version 1 have ingested=0 and expire under any positive cutoff. Redelivering original fragments after compaction re-adds them (the merged view is unchanged).
- Critical path edges beyond calls need `follows_from` or `retry_of` attributes on spans, which the tracer does not set for you. Without them only call and sequence edges are inferred. Replay needs `replay.input` and `replay.output` attributes, also not set by the tracer.
- `critical_path` in the baseline analysis picks the longest child at each level, a heuristic and not a causal critical path. `blocking_path` is the more careful one.
