# STATUS

Measured on 2026-12-02 in a container with 2 shared CPUs. Load average at the start of the final run: 1.55, 0.87, 0.35.

## Size
- Application source (`git ls-files 'agent_trace/*.py'`): 1380 physical lines, 1170 non-blank.
- Test source (`git ls-files 'tests/*.py'`): 787 physical lines, 655 non-blank.
- New in this round: `store.py` 168, `assemble.py` 177, `anomaly.py` 54, `simulate.py` 47 lines, plus a CLI extension and `tests/test_store.py`.

## Tests
- 59 tests, 59 passed, 0 failed, 2.42 s (`python -m coverage run -m pytest -q`). The same 59 pass under `python -m unittest discover -s tests -t .`. The 50 original tests are included and unchanged.
- Coverage (line, coverage 7.18.0): 98 percent total. `store.py` 92, `assemble.py` 100, `anomaly.py` 97, `simulate.py` 100, `cli.py` 94. The SIGKILL test runs the writer in a child process, which this coverage run does not trace.
- `ruff check .` and `mypy` pass.
- The SIGKILL recovery test was repeated five times in isolation, all passed.

## Benchmarks (`bench/bench_store.py`, `bench/results.txt`, load 0.87 at start)
Ingest of 25-fragment batches from N threads, then read and merge, then assemble. SQLite WAL.
- synchronous=FULL, 1 thread, 2000 fragments: 27,339 fragments/s. 4 threads, 8000: 27,613/s.
- synchronous=NORMAL, 1 thread: 112,010/s. 4 threads: 73,711/s.
- Read and merge of 8000 fragments: 56 to 80 ms. Assembly of the same trace: 35 to 51 ms.

Skew recovery against simulator ground truth (`bench/bench_skew.py`, `bench/results_skew.txt`): 200 seeds, 60 spans, 4 services, hidden skew up to 2.0 s, 10 percent of end fragments and 5 percent of spans lost. Parent/child containment violations per trace fell from 5.87 to 2.69. Mean absolute clock error fell from 0.752 s to 0.443 s.

## Not run
- No multi-process concurrent writer test beyond the single SIGKILLed writer.
- No test of OS-level power loss (only process kill). SQLite durability under power loss was not exercised.
- No benchmark above 8000 fragments, no run on a loaded multi-core host.
- An alternative skew estimator that takes the middle of the feasible region was tried and measured worse (error 0.658 s against 0.443 s), so it is not the default.

## Known limitations
- Skew estimation only uses the rule that a synchronous child lies inside its parent. It gives the smallest correction that restores containment, so it cannot recover skew that never violates containment, and asynchronous children (fire and forget, queues) can mislead it. Residual violations remain (2.69 per trace in the simulation).
- Fragments with the same span id but conflicting values resolve deterministically (minimum by canonical JSON, minimum start, maximum end, maximum cost), which hides genuine conflicts rather than reporting them.
- A span fragment set with no start fragment is dropped and reported, not guessed.
- The store keeps every fragment forever. There is no compaction or retention.
- `critical_path` in the baseline analysis picks the longest child at each level, a heuristic and not a causal critical path. `blocking_path` is the more careful one.
