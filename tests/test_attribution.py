"""Unit tests for v0.3.0 per-session attribution (plugin_api.py).

Covers the session→slot map (learn, persist, restart-clear, prune), the
attributed classifier (the asking session's own slot row decides the cause;
engine-wide signals must not leak in), and the _wait_state integration that
ties them together. No network: fetch_engine is monkeypatched.
"""

from __future__ import annotations

import importlib.util
import json
import os
import tempfile
import time
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
API_PATH = ROOT / "dashboard" / "plugin_api.py"


def load_api():
    spec = importlib.util.spec_from_file_location("basalt_status_api_attr_test", API_PATH)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def engine(status=None, v1=None, slots=None):
    return {"status": status or {}, "v1_status": v1 or {}, "slots": slots or [], "errors": []}


def slot_row(**over):
    row = {
        "id": 0, "is_processing": False, "state": "idle", "generated": 0, "tok_s": 0.0,
        "prompt_tokens": 0, "prefill_done": 0, "reused": None, "model": "m1", "started": None,
    }
    row.update(over)
    return row


class AttributedClassifierTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.api = load_api()

    def test_decoding_means_tokens_flow(self):
        row = slot_row(is_processing=True, state="decoding", generated=42, tok_s=99.0)
        self.assertIsNone(self.api.classify_attributed(row, engine()))

    def test_cold_prefill_is_reading(self):
        row = slot_row(is_processing=True, state="prefill", generated=0, tok_s=0.0,
                       prompt_tokens=5000, prefill_done=100)
        self.assertEqual(self.api.classify_attributed(row, engine()), "reading")

    def test_warm_prefill_is_restoring(self):
        row = slot_row(is_processing=True, state="prefill", generated=0, tok_s=0.0, reused=800)
        self.assertEqual(self.api.classify_attributed(row, engine()), "restoring")

    def test_hit_ratio_is_restoring(self):
        row = slot_row(is_processing=True, state="prefill", generated=0, tok_s=0.0,
                       hit={"vram": 0.5, "peer": 0.0, "cpu": 0.0})
        self.assertEqual(self.api.classify_attributed(row, engine()), "restoring")

    def test_engine_wide_file_reads_do_not_leak(self):
        # The misattribution fix: another client's cache activity must not
        # turn the asking session's cold prefill into "restoring".
        row = slot_row(is_processing=True, state="prefill", generated=0, tok_s=0.0)
        eng = engine(status={"pass_counts": {"file_reads": 12}}, slots=[row])
        self.assertEqual(self.api.classify_attributed(row, eng), "reading")

    def test_idle_own_slot_with_queue_waits(self):
        row = slot_row()
        eng = engine(status={"queued": 2}, v1={"concurrency": {"queued": 2, "preempted": 0}})
        self.assertEqual(self.api.classify_attributed(row, eng), "queued")

    def test_idle_own_slot_with_preemption_waits(self):
        row = slot_row()
        eng = engine(v1={"concurrency": {"queued": 0, "preempted": 1}})
        self.assertEqual(self.api.classify_attributed(row, eng), "queued")

    def test_idle_own_slot_quiet_is_no_cause(self):
        row = slot_row()
        self.assertIsNone(self.api.classify_attributed(row, engine()))

    def test_waking_still_wins(self):
        row = slot_row(is_processing=True, state="decoding", generated=5, tok_s=10.0)
        eng = engine(v1={"loading": True})
        self.assertEqual(self.api.classify_attributed(row, eng, show_waking=True), "waking")
        self.assertIsNone(
            self.api.classify_attributed(row, engine(v1={"loading": True}), show_waking=False)
        )


class LearnTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.api = load_api()

    def test_learns_on_strong_evidence(self):
        now = time.time()
        stamp = {"model": "m1", "started_at": now - 3}
        eng = engine(
            status={"slot": 1},
            slots=[
                slot_row(id=0),
                slot_row(id=1, is_processing=True, state="decoding", generated=10,
                         tok_s=50.0, started=now - 2, model="m1"),
            ],
        )
        mapping = {}
        learned = self.api._maybe_learn(mapping, "sess-1", stamp, eng)
        self.assertIsNotNone(learned)
        slot, row = learned
        self.assertEqual(slot, 1)
        self.assertEqual(mapping["sess-1"]["slot"], 1)

    def test_window_too_old_does_not_learn(self):
        now = time.time()
        stamp = {"model": "m1", "started_at": now - 120}
        eng = engine(
            status={"slot": 1},
            slots=[slot_row(id=1, is_processing=True, generated=10, tok_s=50.0,
                            started=now - 30, model="m1")],
        )
        self.assertIsNone(self.api._maybe_learn({}, "s", stamp, eng))

    def test_model_mismatch_does_not_learn(self):
        now = time.time()
        stamp = {"model": "m1", "started_at": now - 2}
        eng = engine(
            status={"slot": 1},
            slots=[slot_row(id=1, is_processing=True, generated=10, tok_s=50.0,
                            started=now - 1, model="other")],
        )
        self.assertIsNone(self.api._maybe_learn({}, "s", stamp, eng))

    def test_idle_row_does_not_learn(self):
        now = time.time()
        stamp = {"model": "m1", "started_at": now - 2}
        eng = engine(status={"slot": 1}, slots=[slot_row(id=1, started=now - 1, model="m1")])
        self.assertIsNone(self.api._maybe_learn({}, "s", stamp, eng))

    def test_no_status_slot_does_not_learn(self):
        now = time.time()
        stamp = {"model": "m1", "started_at": now - 2}
        eng = engine(status={}, slots=[slot_row(id=1, is_processing=True, started=now - 1, model="m1")])
        self.assertIsNone(self.api._maybe_learn({}, "s", stamp, eng))


class SlotMapTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.api = load_api()

    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self._old_home = os.environ.get("HERMES_HOME")
        os.environ["HERMES_HOME"] = self._tmp.name

    def tearDown(self):
        self._tmp.cleanup()
        if self._old_home is None:
            os.environ.pop("HERMES_HOME", None)
        else:
            os.environ["HERMES_HOME"] = self._old_home

    def _seed(self, state):
        path = self.api.slotmap_path()
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(state))

    def test_restart_clears_map(self):
        self._seed({"engine_started": 100.0, "map": {"s": {"slot": 0, "since": 1.0}}})
        out = self.api.load_slot_map(200.0)
        self.assertEqual(out["map"], {})

    def test_unknown_generation_keeps_map(self):
        self._seed({"engine_started": 100.0, "map": {"s": {"slot": 0, "since": 1.0}}})
        out = self.api.load_slot_map(0)
        self.assertIn("s", out["map"])

    def test_matching_generation_keeps_map(self):
        self._seed({"engine_started": 100.0, "map": {"s": {"slot": 0, "since": 1.0}}})
        out = self.api.load_slot_map(100.0)
        self.assertIn("s", out["map"])

    def test_prunes_oldest_beyond_cap(self):
        big = {f"s{i}": {"slot": i % 3, "since": float(i)} for i in range(self.api.SLOTMAP_MAX + 20)}
        self._seed({"engine_started": 5.0, "map": big})
        out = self.api.load_slot_map(5.0)
        self.assertEqual(len(out["map"]), self.api.SLOTMAP_MAX)
        self.assertIn(f"s{self.api.SLOTMAP_MAX + 19}", out["map"])  # newest survives


class WaitStateAttributionTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.api = load_api()

    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self._old_home = os.environ.get("HERMES_HOME")
        os.environ["HERMES_HOME"] = self._tmp.name
        self._old_fetch = self.api.fetch_engine

    def tearDown(self):
        self.api.fetch_engine = self._old_fetch
        self._tmp.cleanup()
        if self._old_home is None:
            os.environ.pop("HERMES_HOME", None)
        else:
            os.environ["HERMES_HOME"] = self._old_home

    def _stamp(self, session="sess-1", **over):
        entry = {
            "api_request_id": "r1", "turn_id": "t1", "model": "m1",
            "base_url": "http://localhost:11434/v1", "started_at": time.time() - 3,
        }
        entry.update(over)
        path = self.api.state_path()
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps({session: entry}))

    def test_own_slot_decoding_suppresses_heuristic_cause(self):
        # The user-observed bug: another slot prefilling (engine-wide signal)
        # while the asking session's own slot is already decoding. The
        # heuristic would say "reading"; attribution must say nothing.
        self._stamp()
        now = time.time()
        eng = engine(
            status={"slot": 0, "queued": 0},
            v1={"concurrency": {"queued": 0, "serving": 3, "running": 1, "preempted": 0}, "started": 7.0},
            slots=[
                slot_row(id=0, is_processing=True, state="decoding", generated=120,
                         tok_s=80.0, started=now - 2, model="m1"),
                slot_row(id=1, is_processing=True, state="prefill", generated=0,
                         tok_s=0.0, started=now - 1, model="m1", prompt_tokens=9000),
            ],
        )
        self.api.fetch_engine = lambda *a, **k: eng
        out = self.api._wait_state("sess-1")
        self.assertTrue(out["in_flight"])
        self.assertTrue(out["attributed"])
        self.assertEqual(out["slot"], 0)
        self.assertIsNone(out["cause"])
        # the mapping persisted for the next poll
        stored = json.loads(self.api.slotmap_path().read_text())
        self.assertEqual(stored["map"]["sess-1"]["slot"], 0)

    def test_learning_then_warm_restore_on_next_poll(self):
        self._stamp()
        now = time.time()
        cold = engine(
            status={"slot": 2, "queued": 0},
            v1={"concurrency": {"queued": 0, "preempted": 0}, "started": 9.0},
            slots=[slot_row(id=2, is_processing=True, state="prefill", generated=0,
                            tok_s=0.0, started=now - 1, model="m1", prompt_tokens=4000)],
        )
        self.api.fetch_engine = lambda *a, **k: cold
        out = self.api._wait_state("sess-1")
        self.assertTrue(out["in_flight"])
        self.assertTrue(out["attributed"])  # same-poll attribution on strong evidence
        self.assertEqual(out["slot"], 2)
        self.assertEqual(out["cause"], "reading")  # cold prefill on the own slot
        stored = json.loads(self.api.slotmap_path().read_text())
        self.assertEqual(stored["map"]["sess-1"]["slot"], 2)

        warm = engine(
            status={"slot": 2, "queued": 0},
            v1={"concurrency": {"queued": 0, "preempted": 0}, "started": 9.0},
            slots=[slot_row(id=2, is_processing=True, state="prefill", generated=0,
                            tok_s=0.0, started=now - 1, model="m1", reused=500)],
        )
        self.api.fetch_engine = lambda *a, **k: warm
        out2 = self.api._wait_state("sess-1")
        self.assertTrue(out2["attributed"])
        self.assertEqual(out2["cause"], "restoring")  # mapped row, per-slot cache signal

    def test_cloud_call_never_attributed(self):
        self._stamp(base_url="https://api.example.com/v1")
        now = time.time()
        eng = engine(
            status={"slot": 0},
            v1={"concurrency": {"queued": 0}, "started": 7.0},
            slots=[slot_row(id=0, is_processing=True, state="decoding", generated=5,
                            tok_s=10.0, started=now - 1, model="m1")],
        )
        self.api.fetch_engine = lambda *a, **k: eng
        out = self.api._wait_state("sess-1")
        self.assertFalse(out["in_flight"])  # proven-match rule still guards
        self.assertFalse(out["attributed"])


if __name__ == "__main__":
    unittest.main()