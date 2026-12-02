"""Benchmark: ingest throughput (threads, durability modes) and assembly time. Run: python bench/bench_store.py"""
import os
import tempfile
import threading
import time

from agent_trace import assemble, store


def ingest(sync, threads, per_thread=2000, batch=25):
    with tempfile.TemporaryDirectory() as d:
        s = store.SpanStore(os.path.join(d, "b.db"), synchronous=sync)

        def work(w):
            for b in range(per_thread // batch):
                s.ingest([{"trace": "t", "span": f"{w}-{b}-{i}", "start": float(i), "end": i + 1.0, "name": "x"} for i in range(batch)])

        ts = [threading.Thread(target=work, args=(w,)) for w in range(threads)]
        t0 = time.perf_counter()
        [t.start() for t in ts]
        [t.join() for t in ts]
        dt = time.perf_counter() - t0
        n = s.fragment_count()
        t1 = time.perf_counter()
        recs = s.spans("t")
        read = time.perf_counter() - t1
        t2 = time.perf_counter()
        assemble.assemble(recs)
        asm = time.perf_counter() - t2
        return n, dt, read, asm


with open("/proc/loadavg") as fh:
    print("load:", fh.read().strip())
for sync in ("FULL", "NORMAL"):
    for threads in (1, 4):
        n, dt, read, asm = ingest(sync, threads)
        print(f"sync={sync:<6} threads={threads} fragments={n} ingest={n / dt:,.0f}/s read+merge={read * 1000:.0f}ms assemble={asm * 1000:.0f}ms")
