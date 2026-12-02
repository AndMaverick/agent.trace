import contextlib
import io
import json
import os
import pathlib
import random
import shutil
import signal
import sqlite3
import subprocess
import sys
import tempfile
import threading
import time
import unittest

from agent_trace import anomaly, assemble, cli, simulate, store
from agent_trace.model import Span


def frags(n_spans=30, seed=1, trace="t1"):
    """A tree of spans split into start and end fragments across two services."""
    rng = random.Random(seed)
    out = []
    for i in range(n_spans):
        parent = None if i == 0 else str(rng.randrange(0, i))
        start = float(i)
        out.append({"trace": trace, "span": str(i), "parent": parent, "service": "a" if i % 2 else "b", "name": f"n{i % 5}", "start": start})
        out.append({"trace": trace, "span": str(i), "end": start + 100 - i, "cost": 0.5})
    return out


WRITER = """
import sys
from agent_trace import store
s = store.SpanStore(sys.argv[1])
b = 0
while True:
    s.ingest([{"trace": "t", "span": f"{b}-{i}", "start": float(i)} for i in range(5)])
    print(b, flush=True)
    b += 1
"""


MP_WRITER = """
import sys
from agent_trace import store
s = store.SpanStore(sys.argv[1])
w, n = int(sys.argv[2]), int(sys.argv[3])
for b in range(n):
    s.ingest([{"trace": "t", "span": f"{w}-{b}-{i}", "start": float(i)} for i in range(5)])
    print(b, flush=True)
"""


class StoreTests(unittest.TestCase):
    def setUp(self):
        self._dir = tempfile.TemporaryDirectory()
        self.addCleanup(self._dir.cleanup)
        self.tmp = pathlib.Path(self._dir.name)

    def test_merge_is_order_independent_and_idempotent(self):
        tmp_path = self.tmp

        base = frags()
        results = []
        for seed in range(5):
            shuffled = base + base[:10]  # includes redelivery
            random.Random(seed).shuffle(shuffled)
            s = store.SpanStore(str(tmp_path / f"{seed}.db"))
            s.ingest(shuffled)
            results.append(json.dumps(s.spans("t1"), sort_keys=True))
            assert s.fragment_count() == len(base)
        assert len(set(results)) == 1

    def test_bad_fragment_rejects_whole_batch(self):
        tmp_path = self.tmp

        s = store.SpanStore(str(tmp_path / "a.db"))
        with self.assertRaises(ValueError):
            s.ingest([{"trace": "t", "span": "1", "start": 1.0}, {"trace": "t", "span": "2", "start": float("nan")}])
        assert s.fragment_count() == 0
        for bad in ({"span": "1"}, {"trace": "t", "span": "1", "bogus": 1}, {"trace": "t", "span": "1", "cost": -1}, {"trace": "t", "span": "1", "start": True}):
            with self.assertRaises(ValueError):
                store.validate(bad)

    def test_concurrent_writers_lose_nothing(self):
        tmp_path = self.tmp

        path = str(tmp_path / "c.db")
        s = store.SpanStore(path)
        errors = []

        def work(w):
            try:
                for b in range(20):
                    s.ingest([{"trace": "t", "span": f"{w}-{b}-{i}", "start": float(i), "name": "x"} for i in range(10)])
            except Exception as exc:  # pragma: no cover
                errors.append(exc)
            finally:
                s.close()

        threads = [threading.Thread(target=work, args=(w,)) for w in range(8)]
        [t.start() for t in threads]
        [t.join() for t in threads]
        assert not errors
        assert s.fragment_count() == 8 * 20 * 10
        assert s.check() == "ok"


    def test_sigkill_mid_ingest_keeps_only_whole_batches(self):
        tmp_path = self.tmp

        path = str(tmp_path / "k.db")
        proc = subprocess.Popen([sys.executable, "-c", WRITER, path], stdout=subprocess.PIPE, text=True, cwd=os.getcwd())
        acked = -1
        for line in proc.stdout:
            acked = int(line)
            if acked >= 15:
                break
        os.kill(proc.pid, signal.SIGKILL)
        proc.wait()
        proc.stdout.close()
        s = store.SpanStore(path)
        assert s.check() == "ok"
        n = s.fragment_count()
        assert n % 5 == 0  # batches are atomic
        assert n >= (acked + 1) * 5  # every acknowledged batch survived

    def test_assemble_repairs_orphans_cycles_open_spans(self):

        recs = [
            {"trace": "t", "span": "r", "parent": None, "service": "a", "name": "root", "kind": "span", "start": 0.0, "end": 10.0, "cost": 0, "error": None, "attrs": {}, "events": []},
            {"trace": "t", "span": "o", "parent": "ghost", "service": "a", "name": "orph", "kind": "span", "start": 2.0, "end": 4.0, "cost": 0, "error": None, "attrs": {}, "events": []},
            {"trace": "t", "span": "c1", "parent": "c2", "service": "a", "name": "c1", "kind": "span", "start": 1.0, "end": 3.0, "cost": 0, "error": None, "attrs": {}, "events": []},
            {"trace": "t", "span": "c2", "parent": "c1", "service": "a", "name": "c2", "kind": "span", "start": 2.0, "end": 3.0, "cost": 0, "error": None, "attrs": {}, "events": []},
            {"trace": "t", "span": "open", "parent": "r", "service": "a", "name": "open", "kind": "span", "start": 5.0, "end": None, "cost": 0, "error": None, "attrs": {}, "events": []},
            {"trace": "t", "span": "nostart", "parent": "r", "service": "a", "name": "ns", "kind": "span", "start": None, "end": 5.0, "cost": 0, "error": None, "attrs": {}, "events": []},
        ]
        asm = assemble.assemble(recs)
        kinds = sorted(r["kind"] for r in asm.repairs)
        assert kinds == ["closed_open_span", "cycle_cut", "dropped_no_start", "synthetic_parent"]
        by = {s.name: s for s in asm.spans}
        assert by["<missing ghost>"].attrs["synthetic"] and by["orph"].parent == by["<missing ghost>"].id
        assert by["open"].end == 5.0 and by["open"].attrs["truncated"]
        assert by["c2"].parent is None  # c2 started last, so its edge is cut

    def test_clock_skew_estimated_and_corrected(self):

        def r(span, parent, svc, start, end):
            return {"trace": "t", "span": span, "parent": parent, "service": svc, "name": span, "kind": "span", "start": start, "end": end,
                    "cost": 0, "error": None, "attrs": {}, "events": []}
        # service b runs 5 seconds behind: its child appears before the parent starts
        recs = [r("p", None, "a", 100.0, 110.0), r("c", "p", "b", 96.0, 100.0 + 2), r("g", "c", "b", 97.0, 98.0)]
        asm = assemble.assemble(recs)
        assert asm.offsets == {"b": 4.0}
        by = {s.name: s for s in asm.spans}
        assert by["c"].start >= by["p"].start and by["c"].end <= by["p"].end
        assert assemble.assemble(recs, correct_skew=False).offsets == {}

    def test_failure_attribution_and_tokens(self):

        def r(span, parent, svc, err=None, kind="span", attrs=None):
            return {"trace": "t", "span": span, "parent": parent, "service": svc, "name": span, "kind": kind, "start": 0.0 + len(span), "end": 50.0,
                    "cost": 0.25 if kind == "llm" else 0.0, "error": err, "attrs": attrs or {}, "events": []}
        recs = [r("root", None, "a", "E: boom"), r("mid", "root", "b", "E: boom"), r("leaf", "mid", "b", "E: boom"),
                r("llm", "root", "b", kind="llm", attrs={"gen_ai.usage.input_tokens": 10, "gen_ai.usage.output_tokens": 4})]
        asm = assemble.assemble(recs)
        causes = assemble.attribute_failure(asm)
        assert len(causes) == 1 and causes[0]["span"] == "leaf" and causes[0]["propagated_to"] == ["mid", "root"]
        assert assemble.token_accounting(asm)["b"] == {"input_tokens": 10, "output_tokens": 4, "cost": 0.25, "llm_calls": 1}

    def test_anomaly_robust_z(self):

        spans = [Span(i, None, "call", 0.0, 1.0 + (i % 3) * 0.01) for i in range(20)] + [Span(99, None, "call", 0.0, 9.0), Span(98, None, "few", 0.0, 99.0)]
        found = anomaly.detect(spans)
        assert [a.span_id for a in found] == [99]
        flat = [Span(i, None, "f", 0.0, 1.0) for i in range(10)] + [Span(50, None, "f", 0.0, 4.0)]
        assert [a.span_id for a in anomaly.detect(flat)] == [50]  # MAD is zero, fallback applies
        with self.assertRaises(ValueError):
            anomaly.detect([], threshold=0)

    def test_random_corruption_never_crashes_and_is_order_independent(self):
        tmp_path = self.tmp

        rng = random.Random(7)
        for round_ in range(40):
            n = rng.randrange(1, 25)
            base = []
            for i in range(n):
                f = {"trace": "t", "span": str(i), "service": rng.choice("abc"), "name": rng.choice(["x", "y", None])}
                if rng.random() < 0.9:
                    f["start"] = rng.uniform(0, 50)
                if rng.random() < 0.7:
                    f["end"] = rng.uniform(0, 100)
                if rng.random() < 0.8:
                    f["parent"] = str(rng.randrange(0, n + 3))  # may be missing, may be itself, may form cycles
                if rng.random() < 0.2:
                    f["error"] = "E: x"
                base.append(f)
            outs = []
            for k in range(3):
                frs = list(base)
                random.Random(k).shuffle(frs)
                s = store.SpanStore(str(tmp_path / f"{round_}-{k}.db"))
                s.ingest(frs)
                asm = assemble.assemble(s.spans("t"))
                ids = {x.id for x in asm.spans}
                assert all(x.parent is None or x.parent in ids for x in asm.spans)
                assert all(x.end is not None for x in asm.spans)
                outs.append([(x.name, x.parent, x.start, x.end) for x in asm.spans])
                assemble.attribute_failure(asm)
                s.close()
            assert outs[0] == outs[1] == outs[2]

    def test_cli_ingest_and_assemble(self):
        tmp_path = self.tmp

        src = tmp_path / "f.jsonl"
        src.write_text("\n".join(json.dumps(f) for f in frags(6)))
        db = str(tmp_path / "x.db")

        def run(*argv):
            buf = io.StringIO()
            with contextlib.redirect_stdout(buf):
                assert cli.main(list(argv)) == 0
            return json.loads(buf.getvalue())

        assert run("ingest", db, str(src)) == {"received": 12, "new": 12}
        assert run("ingest", db, str(src))["new"] == 0
        assert run("assemble", db, "--anomalies")["spans"] == 6

    def test_simulator_is_deterministic_and_skew_correction_helps(self):
        self.assertEqual(simulate.simulate(3).fragments, simulate.simulate(3).fragments)
        before = after = 0
        for seed in range(30):
            sim = simulate.simulate(seed, spans=50, services=4)
            with store.SpanStore(str(self.tmp / f"s{seed}.db"), synchronous="NORMAL") as s:
                s.ingest(sim.fragments)
                recs = s.spans("sim")
            for flag in (False, True):
                asm = assemble.assemble(recs, correct_skew=flag)
                by = {x.id: x for x in asm.spans}
                bad = sum(1 for x in asm.spans if x.parent is not None and (x.start < by[x.parent].start - 1e-9 or x.end > by[x.parent].end + 1e-9))
                if flag:
                    after += bad
                else:
                    before += bad
        self.assertLess(after, before * 0.7)  # measured ratio is about 0.46; the bound leaves room for seed variation

    def test_upgrade_from_shipped_v0_schema(self):
        # fixture written by the store code at commit a4a98d1 (schema without user_version or the ingested column)
        fixture = pathlib.Path(__file__).parent / "fixtures" / "schema_v0_a4a98d1.db"
        db = self.tmp / "old.db"
        shutil.copy(fixture, db)
        self.assertEqual(sqlite3.connect(str(db)).execute("PRAGMA user_version").fetchone()[0], 0)
        with store.SpanStore(str(db)) as s:
            self.assertEqual(s.version(), store.SCHEMA_VERSION)
            self.assertEqual(s.fragment_count(), 2)
            rec = s.spans("t")[0]
            self.assertEqual((rec["start"], rec["end"]), (1.0, 3.0))
            self.assertEqual(s.ingest([{"trace": "t", "span": "1", "start": 1.0, "name": "x"}]), 0)  # old rows keep their dedupe digests
            self.assertEqual(s.ingest([{"trace": "t", "span": "2", "start": 2.0}]), 1)
            self.assertEqual(s.check(), "ok")

    def test_upgrade_is_idempotent_and_newer_schema_is_refused(self):
        path = str(self.tmp / "n.db")
        store.SpanStore(path).close()
        store.SpanStore(path).close()
        conn = sqlite3.connect(path)
        conn.execute("PRAGMA user_version=99")
        conn.close()
        with self.assertRaises(store.SchemaError):
            store.SpanStore(path)

    def test_concurrent_open_of_old_database_upgrades_once(self):
        db = self.tmp / "old2.db"
        shutil.copy(pathlib.Path(__file__).parent / "fixtures" / "schema_v0_a4a98d1.db", db)
        errors = []

        def work():
            try:
                with store.SpanStore(str(db)) as s:
                    assert s.version() == store.SCHEMA_VERSION
            except Exception as exc:  # pragma: no cover
                errors.append(exc)

        ts = [threading.Thread(target=work) for _ in range(6)]
        [x.start() for x in ts]
        [x.join() for x in ts]
        self.assertEqual(errors, [])

    def test_compact_keeps_merged_view_and_expire_removes_old_traces(self):
        with store.SpanStore(str(self.tmp / "c.db")) as s:
            s.ingest(frags(20, trace="old"))
            before = json.dumps(s.spans("old"), sort_keys=True)
            self.assertEqual(s.compact(), 20)
            self.assertEqual(s.fragment_count(), 20)
            self.assertEqual(json.dumps(s.spans("old"), sort_keys=True), before)
            self.assertEqual(s.compact(), 0)
            self.assertEqual(s.ingest(frags(20, trace="old")), 40)  # redelivery after compaction re-adds rows but cannot change the view
            self.assertEqual(json.dumps(s.spans("old"), sort_keys=True), before)
            cutoff = time.time() + 1
            s.ingest(frags(5, trace="new"))
            self.assertEqual(s.expire(cutoff - 0.5 - 1), 0)  # nothing is older than a cutoff in the past
            self.assertGreater(s.expire(time.time() + 1), 0)
            self.assertEqual(s.traces(), [])

    def test_multi_process_writers_one_sigkilled(self):
        path = str(self.tmp / "mp.db")
        store.SpanStore(path).close()
        script = MP_WRITER
        procs = [subprocess.Popen([sys.executable, "-c", script, path, str(w), "40" if w else "100000"], stdout=subprocess.PIPE, text=True)
                 for w in range(4)]
        victim = procs[0]
        acked_victim = -1
        for line in victim.stdout:
            acked_victim = int(line)
            if acked_victim >= 20:
                break
        os.kill(victim.pid, signal.SIGKILL)
        victim.wait()
        survivors = {}
        for w, p in enumerate(procs[1:], start=1):
            survivors[w] = [int(x) for x in p.stdout.read().split()]
            self.assertEqual(p.wait(), 0)
        for p in procs:
            p.stdout.close()
        with store.SpanStore(path) as s:
            self.assertEqual(s.check(), "ok")
            n = s.fragment_count()
            by_writer = dict.fromkeys(range(4), 0)
            for sp in s.spans("t"):
                by_writer[int(sp["span"].split("-")[0])] += 1
            for w in (1, 2, 3):
                self.assertEqual(by_writer[w], 40 * 5)  # survivors lost nothing despite the kill and the contention
            self.assertEqual(by_writer[0] % 5, 0)  # the killed writer left only whole batches
            self.assertGreaterEqual(by_writer[0], (acked_victim + 1) * 5)
            self.assertEqual(n, sum(by_writer.values()))


if __name__ == "__main__":
    unittest.main()
