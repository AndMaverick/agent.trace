"""Critical path stability under noise, scored against the noise-free simulation. Run: PYTHONPATH=. python bench/bench_causal.py"""
import statistics

from agent_trace import assemble, causal, simulate, store


def path_ids(sim, **kw):
    s = store.SpanStore(":memory:")
    s.ingest(sim.fragments)
    asm = assemble.assemble(s.spans("sim"), **kw)
    cp = causal.critical_path(asm)
    inv = {v: k for k, v in asm.ids.items()}
    return {inv[i] for i, d in cp.spans.items() if d > 1e-9}, cp


jac, cons = [], []
for seed in range(200):
    clean = simulate.simulate(seed, spans=60, services=4, max_skew=0.0, end_loss=0.0, span_loss=0.0)
    noisy = simulate.simulate(seed, spans=60, services=4, max_skew=2.0, end_loss=0.1, span_loss=0.05)
    a, cpa = path_ids(clean)
    b, cpb = path_ids(noisy)
    jac.append(len(a & b) / len(a | b))
    cons.append(abs(cpa.total - (sum(cpa.spans.values()) + sum(e.latency for e in cpa.edges))))
print("seeds=200 spans=60 services=4")
print(f"max conservation error on noise-free traces (s): {max(cons):.2e}")
print(f"critical path span-set Jaccard, noisy vs noise-free: mean {statistics.mean(jac):.3f} median {statistics.median(jac):.3f}")
