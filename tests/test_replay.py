import unittest

from agent_trace import assemble, replay


def call(span, parent, svc, name, start, arg, out=None, err=None):
    return {"trace": "t", "span": span, "parent": parent, "service": svc, "name": name, "kind": "span", "start": start, "end": start + 0.5,
            "cost": 0, "error": err, "attrs": {"replay.input": arg, **({"replay.output": out} if err is None else {})}, "events": []}


def recorded():
    return assemble.assemble([
        {"trace": "t", "span": "root", "parent": None, "service": "orch", "name": "run", "kind": "span", "start": 0.0, "end": 20.0, "cost": 0,
         "error": None, "attrs": {}, "events": []},
        call("1", "root", "planner", "llm", 1.0, {"q": "x"}, "plan: search"),
        call("2", "root", "planner", "search", 2.0, {"term": "a"}, None, err="Timeout: slow"),
        call("3", "root", "planner", "search", 3.0, {"term": "a"}, ["r1", "r2"]),
        call("4", "root", "writer", "llm", 4.0, {"docs": ["r1", "r2"]}, "final"),
    ])


def planner(call):
    plan = call("llm", {"q": "x"})
    for _ in range(2):  # retry once on failure
        try:
            docs = call("search", {"term": "a"})
            break
        except replay.RecordedError:
            continue
    return plan, docs


class ReplayTests(unittest.TestCase):
    def test_faithful_replay_has_no_divergence_and_retry_replays(self):
        rec = replay.Recording(recorded())
        self.assertEqual(rec.agents(), ["planner", "writer"])
        self.assertEqual(replay.check(rec, "planner", planner), [])
        self.assertEqual(replay.check(replay.Recording(recorded()), "writer", lambda c: c("llm", {"docs": ["r1", "r2"]})), [])

    def test_changed_input_is_detected(self):
        rec = replay.Recording(recorded())
        problems = replay.check(rec, "planner", lambda c: c("llm", {"q": "different"}))
        self.assertTrue(problems[0].startswith("planner: expected llm("))
        self.assertEqual(len(problems), 1 + 2)  # plus the two recorded search calls never made

    def test_extra_and_missing_calls_are_detected(self):
        rec = replay.Recording(recorded())
        extra = replay.check(rec, "writer", lambda c: (c("llm", {"docs": ["r1", "r2"]}), c("llm", {"again": 1})))
        self.assertEqual(len(extra), 1)
        self.assertIn("unrecorded extra call", extra[0])
        rec = replay.Recording(recorded())
        missing = replay.check(rec, "planner", lambda c: c("llm", {"q": "x"}))
        self.assertEqual(len(missing), 2)
        self.assertIn("never replayed", missing[0])

    def test_recording_is_independent_of_fragment_arrival_order(self):
        import random

        from agent_trace import store
        base = [
            {"trace": "t", "span": str(i), "parent": None, "service": "planner", "name": "llm", "start": float(i), "end": i + 0.5,
             "attrs": {"replay.input": {"n": i}, "replay.output": i * 2}} for i in range(12)]
        frags = [{k: v for k, v in r.items() if k not in ("end",)} for r in base] + [{"trace": "t", "span": r["span"], "end": r["end"]} for r in base]
        seen = []
        for seed in range(4):
            shuffled = list(frags)
            random.Random(seed).shuffle(shuffled)
            with store.SpanStore(":memory:") as s:
                s.ingest(shuffled)
                seen.append(replay.Recording(assemble.assemble(s.spans("t"))).calls)
        self.assertTrue(all(x == seen[0] for x in seen))
        self.assertEqual([c.input for c in seen[0]["planner"]][:2], ['{"n":0}', '{"n":1}'])
        self.assertEqual(replay.check(replay.Recording(assemble.assemble([])), "planner", lambda c: None), [])


if __name__ == "__main__":
    unittest.main()
