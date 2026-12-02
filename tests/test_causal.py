import unittest

from agent_trace import assemble, causal, simulate, store


def rec(span, parent, svc, s, e, attrs=None):
    return {"trace": "t", "span": span, "parent": parent, "service": svc, "name": span, "kind": "span", "start": s, "end": e,
            "cost": 0, "error": None, "attrs": attrs or {}, "events": []}


class CausalTests(unittest.TestCase):
    def test_handoff_chain_known_answer(self):
        asm = assemble.assemble([rec("root", None, "o", 0, 10), rec("a", "root", "a1", 1, 4), rec("p", "root", "a3", 2, 3),
                                 rec("b", "root", "a2", 5, 9, {"follows_from": ["a"]}), rec("b1", "b", "a2", 6, 8)])
        cp = causal.critical_path(asm)
        d = causal.describe(asm, cp)
        self.assertEqual(d["by_name"], {"root": 1.0, "a": 3.0, "b": 1.0, "b1": 2.0})  # p is parallel, so it is off the path
        self.assertEqual(d["edge_wait"], {"handoff": 1.0, "call": 2.0})
        self.assertAlmostEqual(d["attributed"], 10.0)

    def test_retry_and_cross_subtree_handoff(self):
        asm = assemble.assemble([
            rec("root", None, "o", 0, 20),
            rec("agent1", "root", "x", 0, 8), rec("tool1", "agent1", "x", 1, 7),
            rec("agent2", "root", "y", 9, 19), rec("try1", "agent2", "y", 10, 12), rec("try2", "agent2", "y", 13, 18, {"retry_of": "try1"}),
        ])
        # handoff from a span inside agent1 to agent2 projects onto agent1 -> agent2
        asm2 = assemble.assemble([rec("root", None, "o", 0, 20), rec("agent1", "root", "x", 0, 8), rec("tool1", "agent1", "x", 1, 7),
                                  rec("agent2", "root", "y", 9, 19, {"follows_from": ["tool1"]})])
        cp = causal.critical_path(asm)
        self.assertEqual(cp.edge_latency()["retry"], 1.0)
        self.assertAlmostEqual(causal.describe(asm, cp)["attributed"], 20.0)
        cp2 = causal.critical_path(asm2)
        self.assertEqual(cp2.edge_latency()["handoff"], 1.0)
        self.assertIn("tool1", {s.name for s in asm2.spans if s.id in cp2.spans})

    def test_empty_and_single(self):
        self.assertEqual(causal.critical_path(assemble.assemble([])).total, 0.0)
        cp = causal.critical_path(assemble.assemble([rec("only", None, "o", 2, 5)]))
        self.assertEqual((cp.total, sum(cp.spans.values())), (3.0, 3.0))

    def test_time_is_conserved_on_noisy_simulated_traces(self):
        for seed in range(40):
            sim = simulate.simulate(seed, spans=50, services=4)
            with store.SpanStore(":memory:") as s:
                s.ingest(sim.fragments)
                asm = assemble.assemble(s.spans("sim"))
            d = causal.describe(asm, causal.critical_path(asm))
            self.assertAlmostEqual(d["attributed"], d["total"], places=9)
            self.assertTrue(all(v >= 0 for v in d["by_name"].values()))

    def test_critical_path_recovered_against_noise_free_ground_truth(self):
        scores = []
        for seed in range(40):
            sets = []
            for kw in ({"max_skew": 0.0, "end_loss": 0.0, "span_loss": 0.0}, {}):
                sim = simulate.simulate(seed, spans=60, services=4, **kw)
                with store.SpanStore(":memory:") as s:
                    s.ingest(sim.fragments)
                    asm = assemble.assemble(s.spans("sim"))
                inv = {v: k for k, v in asm.ids.items()}
                sets.append({inv[i] for i, d in causal.critical_path(asm).spans.items() if d > 1e-9})
            scores.append(len(sets[0] & sets[1]) / len(sets[0] | sets[1]))
        self.assertGreater(sum(scores) / len(scores), 0.6)  # measured over 200 seeds: mean 0.713, median 0.938


if __name__ == "__main__":
    unittest.main()
