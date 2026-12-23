"""Unit tests for the in-flight call registry (``runtime.py``).

The registry is the shared state between the agent-side hooks (which stamp
call start/end) and the dashboard backend (which reads it). It is a small
JSON file under ``$HERMES_HOME/plugin-data/basalt-status/`` so the two halves
work even when they do not share an interpreter.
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
RUNTIME_PATH = ROOT / "runtime.py"


def load_runtime():
    spec = importlib.util.spec_from_file_location("basalt_status_runtime_under_test", RUNTIME_PATH)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


class RegistryTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.runtime = load_runtime()

    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self._old_home = os.environ.get("HERMES_HOME")
        os.environ["HERMES_HOME"] = self._tmp.name

    def tearDown(self):
        if self._old_home is None:
            os.environ.pop("HERMES_HOME", None)
        else:
            os.environ["HERMES_HOME"] = self._old_home
        self._tmp.cleanup()

    def test_start_then_end(self):
        self.runtime.note_call_start(
            "s1", api_request_id="r1", turn_id="t1", model="m", base_url="http://localhost:11434/v1"
        )
        snapshot = self.runtime.inflight()
        self.assertIn("s1", snapshot)
        self.assertEqual(snapshot["s1"]["api_request_id"], "r1")
        self.assertAlmostEqual(snapshot["s1"]["started_at"], time.time(), delta=2)

        self.runtime.note_call_end("s1", api_request_id="r1")
        self.assertNotIn("s1", self.runtime.inflight())

    def test_end_with_foreign_request_id_keeps_entry(self):
        self.runtime.note_call_start("s1", api_request_id="r1")
        self.runtime.note_call_end("s1", api_request_id="r2")
        self.assertIn("s1", self.runtime.inflight())

    def test_end_without_request_id_removes_entry(self):
        self.runtime.note_call_start("s1", api_request_id="r1")
        self.runtime.note_call_end("s1")
        self.assertNotIn("s1", self.runtime.inflight())

    def test_empty_session_id_is_ignored(self):
        self.runtime.note_call_start("", api_request_id="r1")
        self.assertEqual(self.runtime.inflight(), {})
        self.runtime.note_call_end("")
        self.assertEqual(self.runtime.inflight(), {})

    def test_stale_entries_are_pruned_on_write(self):
        self.runtime.note_call_start("old", api_request_id="r0")
        # Age the old entry beyond the TTL by rewriting the file.
        path = self.runtime.state_path()
        state = json.loads(path.read_text(encoding="utf-8"))
        state["old"]["started_at"] = time.time() - (self.runtime.MAX_AGE_S + 60)
        path.write_text(json.dumps(state), encoding="utf-8")

        self.runtime.note_call_start("new", api_request_id="r1")
        snapshot = self.runtime.inflight()
        self.assertNotIn("old", snapshot)
        self.assertIn("new", snapshot)

    def test_corrupt_file_fails_open(self):
        path = self.runtime.state_path()
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text("{not json", encoding="utf-8")
        # A corrupt registry must not raise; the next start rewrites it.
        self.runtime.note_call_start("s1", api_request_id="r1")
        self.assertIn("s1", self.runtime.inflight())

    def test_second_call_for_same_session_replaces_first(self):
        self.runtime.note_call_start("s1", api_request_id="r1")
        self.runtime.note_call_start("s1", api_request_id="r2")
        snapshot = self.runtime.inflight()
        self.assertEqual(snapshot["s1"]["api_request_id"], "r2")


if __name__ == "__main__":
    unittest.main()