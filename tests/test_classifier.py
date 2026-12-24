"""Unit tests for the Basalt Status backend classifier.

The dashboard host loads ``dashboard/plugin_api.py`` as a standalone file
(``import_user_code``), so the module under test must stay self-contained.
These tests load it the same way and exercise the pure classification logic,
base-URL normalization, the in-flight registry reader, and the wait-state
endpoint — no network required.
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
    spec = importlib.util.spec_from_file_location("basalt_status_api_under_test", API_PATH)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def engine(status=None, v1=None, slots=None, errors=None):
    return {
        "status": status or {},
        "v1_status": v1 or {},
        "slots": slots if slots is not None else [],
        "errors": errors or [],
    }


def processing_slot(**over):
    row = {
        "id": 0,
        "is_processing": True,
        "state": "processing",
        "generated": 0,
        "tok_s": 0.0,
        "prompt_tokens": 1000,
        "prefill_done": 500,
        "reused": None,
        "hit": {"vram": 0.0, "peer": 0.0, "cpu": 0.0},
    }
    row.update(over)
    return row


class ClassifyTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.api = load_api()

    def test_idle_engine_is_no_cause(self):
        result = self.api.classify(engine())
        self.assertIsNone(result["cause"])

    def test_queued_is_contention(self):
        result = self.api.classify(
            engine(status={"queued": 2, "busy": True}, v1={"concurrency": {"queued": 0}})
        )
        self.assertEqual(result["cause"], "queued")
        self.assertEqual(result["detail"]["queued"], 2)

    def test_queued_visible_only_in_v1_concurrency(self):
        result = self.api.classify(engine(v1={"concurrency": {"queued": 1}}))
        self.assertEqual(result["cause"], "queued")

    def test_loading_is_waking(self):
        result = self.api.classify(engine(v1={"loading": True}))
        self.assertEqual(result["cause"], "waking")

    def test_asleep_with_auto_load_is_waking(self):
        result = self.api.classify(engine(v1={"asleep": True, "auto_load": True}))
        self.assertEqual(result["cause"], "waking")

    def test_waking_suppressed_falls_through(self):
        result = self.api.classify(
            engine(v1={"loading": True, "concurrency": {"queued": 1}}),
            show_waking=False,
        )
        self.assertEqual(result["cause"], "queued")

    def test_restoring_via_hit_ratio(self):
        slot = processing_slot(hit={"vram": 0.9, "peer": 0.0, "cpu": 0.0})
        result = self.api.classify(engine(slots=[slot], status={"busy": True}))
        self.assertEqual(result["cause"], "restoring")

    def test_restoring_via_reused_tokens(self):
        result = self.api.classify(engine(slots=[processing_slot(reused=123)]))
        self.assertEqual(result["cause"], "restoring")

    def test_restoring_via_conversation_cache_disk_reads(self):
        result = self.api.classify(
            engine(slots=[processing_slot()], status={"pass_counts": {"file_reads": 3}})
        )
        self.assertEqual(result["cause"], "restoring")

    def test_cold_reading_is_reading(self):
        result = self.api.classify(engine(slots=[processing_slot()], status={"busy": True}))
        self.assertEqual(result["cause"], "reading")
        self.assertEqual(result["detail"]["prefill_ratio"], 0.5)
        self.assertEqual(result["detail"]["reading_slots"], 1)

    def test_reading_without_prefill_counts_has_no_ratio(self):
        result = self.api.classify(engine(slots=[processing_slot(prompt_tokens=0)]))
        self.assertEqual(result["cause"], "reading")
        self.assertNotIn("prefill_ratio", result["detail"])

    def test_generating_slots_are_no_cause(self):
        result = self.api.classify(
            engine(slots=[processing_slot(generated=10, tok_s=42.0)])
        )
        self.assertIsNone(result["cause"])
        self.assertEqual(result["detail"]["generating_slots"], 1)

    def test_idle_slot_is_no_cause(self):
        result = self.api.classify(engine(slots=[processing_slot(is_processing=False)]))
        self.assertIsNone(result["cause"])

    def test_slots_may_arrive_wrapped_in_a_dict(self):
        result = self.api.classify(
            engine(slots={"slots": [processing_slot(generated=1, tok_s=9.0)]})
        )
        self.assertIsNone(result["cause"])
        self.assertEqual(result["detail"]["generating_slots"], 1)

    def test_errors_pass_through_to_detail(self):
        result = self.api.classify(engine(errors=["/status: TimeoutError: x"]))
        self.assertEqual(result["detail"]["errors"], ["/status: TimeoutError: x"])
        self.assertIsNone(result["cause"])

    def test_detail_carries_engine_numbers(self):
        result = self.api.classify(
            engine(
                status={"queued": 0},
                v1={
                    "concurrency": {"serving": 3, "running": 1, "queued": 0, "preempted": 0},
                    "model": "qwen4-35b-a3b",
                },
            )
        )
        detail = result["detail"]
        self.assertEqual(detail["serving"], 3)
        self.assertEqual(detail["running"], 1)
        self.assertEqual(detail["model"], "qwen4-35b-a3b")

    def test_slot_readiness_counts_processing_slots(self):
        rows = [
            processing_slot(),
            processing_slot(generated=5, tok_s=10.0),
            processing_slot(is_processing=False),
        ]
        result = self.api.classify(engine(slots=rows, v1={"concurrency": {"serving": 3}}))
        detail = result["detail"]
        self.assertEqual(detail["slots_total"], 3)
        self.assertEqual(detail["slots_busy"], 2)
        self.assertEqual(detail["slots_ready"], 1)

    def test_slot_readiness_falls_back_to_concurrency_without_rows(self):
        result = self.api.classify(engine(v1={"concurrency": {"serving": 3, "running": 1}}))
        detail = result["detail"]
        self.assertEqual(detail["slots_total"], 3)
        self.assertEqual(detail["slots_busy"], 1)
        self.assertEqual(detail["slots_ready"], 2)


class NormBaseTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.api = load_api()

    def test_localhost_and_v1_suffix_normalize_to_same_engine(self):
        self.assertEqual(
            self.api._norm_base("http://localhost:11434/v1"),
            self.api._norm_base("http://127.0.0.1:11434"),
        )

    def test_plain_url_unchanged(self):
        self.assertEqual(self.api._norm_base("http://127.0.0.1:11434/"), "http://127.0.0.1:11434")

    def test_empty_url(self):
        self.assertEqual(self.api._norm_base(""), "")


class InflightRegistryTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.api = load_api()

    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self._old_home = os.environ.get("HERMES_HOME")
        os.environ["HERMES_HOME"] = self._tmp.name
        self.path = Path(self._tmp.name) / "plugin-data" / "basalt-status" / "inflight.json"

    def tearDown(self):
        if self._old_home is None:
            os.environ.pop("HERMES_HOME", None)
        else:
            os.environ["HERMES_HOME"] = self._old_home
        self._tmp.cleanup()

    def _write(self, state):
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self.path.write_text(json.dumps(state), encoding="utf-8")

    def test_fresh_entry_is_in_flight(self):
        self._write({"s1": {"started_at": time.time(), "api_request_id": "r1"}})
        entry = self.api._inflight_for("s1")
        self.assertIsNotNone(entry)
        self.assertEqual(entry["api_request_id"], "r1")

    def test_stale_entry_is_not_in_flight(self):
        self._write({"s1": {"started_at": time.time() - 700, "api_request_id": "r1"}})
        self.assertIsNone(self.api._inflight_for("s1"))

    def test_missing_session_is_not_in_flight(self):
        self._write({"s1": {"started_at": time.time()}})
        self.assertIsNone(self.api._inflight_for("nope"))

    def test_missing_file_is_not_in_flight(self):
        self.assertIsNone(self.api._inflight_for("s1"))

    def test_corrupt_file_is_not_in_flight(self):
        self._write({})
        self.path.write_text("{not json", encoding="utf-8")
        self.assertIsNone(self.api._inflight_for("s1"))

    def test_empty_session_id(self):
        self.assertIsNone(self.api._inflight_for(""))


class WaitStateTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.api = load_api()

    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self._old_home = os.environ.get("HERMES_HOME")
        os.environ["HERMES_HOME"] = self._tmp.name
        self.path = Path(self._tmp.name) / "plugin-data" / "basalt-status" / "inflight.json"
        self._orig_fetch = self.api.fetch_engine
        self.api.fetch_engine = None  # set per test
        self.api.resolve_base_url = lambda: "http://127.0.0.1:11434"

    def tearDown(self):
        if self._old_home is None:
            os.environ.pop("HERMES_HOME", None)
        else:
            os.environ["HERMES_HOME"] = self._old_home
        self._tmp.cleanup()

    def _stamp(self, session_id="s1", base_url="http://localhost:11434/v1", age_s=5.0):
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self.path.write_text(
            json.dumps(
                {
                    session_id: {
                        "started_at": time.time() - age_s,
                        "api_request_id": "r1",
                        "base_url": base_url,
                    }
                }
            ),
            encoding="utf-8",
        )

    def test_idle_call_still_returns_engine_status(self):
        # The chip is persistent: every poll answers with slot readiness even
        # when no call is in flight.
        calls = []

        def fake_fetch(base_url, ttl_ms=300):
            calls.append(base_url)
            return engine(slots=[processing_slot(is_processing=False) for _ in range(3)])

        self.api.fetch_engine = fake_fetch
        result = self.api._wait_state("idle-session")
        self.assertEqual(calls, ["http://127.0.0.1:11434"])
        self.assertFalse(result["in_flight"])
        self.assertIsNone(result["cause"])
        self.assertIsNone(result["elapsed_ms"])
        self.assertEqual(result["detail"]["slots_total"], 3)
        self.assertEqual(result["detail"]["slots_ready"], 3)

    def test_in_flight_call_is_classified(self):
        self._stamp()
        fetched = []

        def fake_fetch(base_url, ttl_ms=300):
            fetched.append(base_url)
            return engine(slots=[processing_slot()], status={"busy": True})

        self.api.fetch_engine = fake_fetch
        result = self.api._wait_state("s1")
        self.assertTrue(result["in_flight"])
        self.assertEqual(result["cause"], "reading")
        self.assertGreaterEqual(result["elapsed_ms"], 5000)
        self.assertEqual(fetched, ["http://127.0.0.1:11434"])

    def test_foreign_provider_call_is_not_in_flight(self):
        self._stamp(base_url="https://api.example.com/v1")
        self.api.fetch_engine = lambda base_url, ttl_ms=300: engine(
            slots=[processing_slot() for _ in range(2)],
            v1={"concurrency": {"serving": 2}},
        )
        result = self.api._wait_state("s1")
        self.assertFalse(result["in_flight"])
        self.assertIsNone(result["elapsed_ms"])
        # Engine status still answers — the slot line is session-independent.
        self.assertEqual(result["detail"]["slots_total"], 2)

    def test_entry_without_base_url_is_not_trusted(self):
        # An empty/missing base_url must never be assumed to be a Basalt call.
        self._stamp(base_url="")
        self.api.fetch_engine = lambda base_url, ttl_ms=300: engine(
            slots=[processing_slot() for _ in range(2)],
            v1={"concurrency": {"serving": 2, "queued": 1}},
        )
        result = self.api._wait_state("s1")
        self.assertFalse(result["in_flight"])
        self.assertIsNone(result["elapsed_ms"])
        # Engine status still answers — the slot line is session-independent.
        self.assertEqual(result["detail"]["slots_total"], 2)


class RouterTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.api = load_api()

    def test_router_exposes_the_two_routes(self):
        router = getattr(self.api, "router", None)
        if router is None:
            self.skipTest("fastapi not available in this interpreter")
        paths = {getattr(route, "path", "") for route in router.routes}
        self.assertIn("/wait-state", paths)
        self.assertIn("/engine", paths)


if __name__ == "__main__":
    unittest.main()