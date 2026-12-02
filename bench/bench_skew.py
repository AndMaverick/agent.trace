"""Score reconstruction against simulator ground truth. Run: PYTHONPATH=. python bench/bench_skew.py"""
import statistics

from agent_trace import assemble, simulate, store


def violations(asm):
    by = {s.id: s for s in asm.spans}
    return sum(1 for s in asm.spans if s.parent is not None and (s.start < by[s.parent].start - 1e-9 or s.end > by[s.parent].end + 1e-9))


rows = []
for seed in range(200):
    sim = simulate.simulate(seed, spans=60, services=4, max_skew=2.0)
    s = store.SpanStore(":memory:")
    s.ingest(sim.fragments)
    recs = s.spans("sim")
    raw = assemble.assemble(recs, correct_skew=False)
    fix = assemble.assemble(recs)
    err = [abs(fix.offsets.get(svc, 0.0) + sim.offsets[svc]) for svc in sim.offsets]  # residual after correction
    base = [abs(sim.offsets[svc]) for svc in sim.offsets]
    rows.append((violations(raw), violations(fix), statistics.mean(err), statistics.mean(base)))
print("seeds=200 spans=60 services=4 max_skew=2.0s end_loss=0.1 span_loss=0.05")
print(f"containment violations per trace: before {statistics.mean(r[0] for r in rows):.2f} after {statistics.mean(r[1] for r in rows):.2f}")
print(f"mean abs clock error (s): before {statistics.mean(r[3] for r in rows):.3f} after {statistics.mean(r[2] for r in rows):.3f}")
