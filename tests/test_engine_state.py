"""Unit tests for the Basalt Status backend engine-state readout.

The dashboard host loads ``dashboard/plugin_api.py`` as a standalone file
(``import_user_code``), so the module under test must stay self-contained.
These tests load it the same way and exercise the pure ``engine_state``
logic and the route shapes — no network required.
"""

from __future__ import annotations

import importlib.util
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


def idle_slot(slot_id=0, **over):
    row = {
        "id": slot_id,
        "is_processing": False,
        "state": "idle",
        "n_ctx": 524288,
        "ctx_used": 249927,
        "tok_s": 0.0,
    }
    row.update(over)
    return row


def busy_slot(slot_id=0, state="decoding", **over):
    row = {
        "id": slot_id,
        "is_processing": True,
        "state": state,
        "tok_s": 421.8,
        "generated": 4810,
        "max_tokens": 6000,
        "prompt_tokens": 41,
        "prefill_done": 41,
        "reused": 0,
        "ctx_used": 4851,
        "n_ctx": 524288,
    }
    row.update(over)
    return row


class EngineStateTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.api = load_api()

    def test_idle_engine_reports_every_slot_idle(self):
        result = self.api.engine_state(engine(slots=[idle_slot(0), idle_slot(1), idle_slot(2)]))
        self.assertEqual([s["state"] for s in result["slots"]], ["idle", "idle", "idle"])
        self.assertEqual(result["slots_total"], 3)
        self.assertEqual(result["slots_busy"], 0)
        self.assertEqual(result["slots_ready"], 3)
        self.assertFalse(result["waking"])
        self.assertEqual(result["queued"], 0)

    def test_slots_are_sorted_by_id(self):
        result = self.api.engine_state(engine(slots=[idle_slot(2), idle_slot(0), idle_slot(1)]))
        self.assertEqual([s["id"] for s in result["slots"]], [0, 1, 2])

    def test_busy_slot_carries_live_numbers(self):
        rows = [idle_slot(0), busy_slot(1), idle_slot(2)]
        result = self.api.engine_state(engine(slots=rows))
        slot = result["slots"][1]
        self.assertTrue(slot["busy"])
        self.assertEqual(slot["state"], "decoding")
        self.assertAlmostEqual(slot["tok_s"], 421.8)
        self.assertEqual(slot["generated"], 4810)
        self.assertEqual(slot["max_tokens"], 6000)
        self.assertEqual(slot["prompt_tokens"], 41)
        self.assertEqual(result["slots_total"], 3)
        self.assertEqual(result["slots_busy"], 1)
        self.assertEqual(result["slots_ready"], 2)

    def test_prefilling_slot_exposes_progress_fields(self):
        row = busy_slot(0, state="prefilling", tok_s=0.0, generated=0, prefill_done=500, prompt_tokens=1000)
        result = self.api.engine_state(engine(slots=[row]))
        slot = result["slots"][0]
        self.assertEqual(slot["state"], "prefilling")
        self.assertEqual(slot["prefill_done"], 500)
        self.assertEqual(slot["prompt_tokens"], 1000)
        # No `started` on the row: no rate can be derived yet.
        self.assertIsNone(slot["prefill_tok_s"])

    def test_prefill_rate_is_derived_from_prefill_done_over_started(self):
        # Live probe shape (engine 0.11.0, state spelled "prefill"):
        # 37,717 of 37,718 tokens done 15.0 s after `started`.
        now = 1798192719.0
        row = busy_slot(
            1, state="prefill", tok_s=0.0, generated=0,
            prompt_tokens=37718, prefill_done=37717, reused=None,
            started=now - 15.0,
        )
        result = self.api.engine_state(engine(slots=[row]), now=now)
        self.assertAlmostEqual(result["slots"][0]["prefill_tok_s"], 37717 / 15.0, places=1)

    def test_prefill_rate_is_null_until_first_chunk_lands(self):
        # The first ~1 s of a live prefill: `prefill_done` is null.
        now = 1798192705.0
        row = busy_slot(
            1, state="prefill", tok_s=0.0, generated=0,
            prompt_tokens=37718, prefill_done=None, reused=None,
            started=now - 0.5,
        )
        result = self.api.engine_state(engine(slots=[row]), now=now)
        self.assertIsNone(result["slots"][0]["prefill_tok_s"])

    def test_decoding_slot_has_no_prefill_rate(self):
        result = self.api.engine_state(engine(slots=[busy_slot(0)]), now=1798192719.0)
        self.assertIsNone(result["slots"][0]["prefill_tok_s"])
        self.assertAlmostEqual(result["slots"][0]["tok_s"], 421.8)

    def test_state_falls_back_from_is_processing(self):
        bare_idle = idle_slot(0)
        del bare_idle["state"]
        result = self.api.engine_state(engine(slots=[bare_idle, busy_slot(1, state=None)]))
        self.assertEqual(result["slots"][0]["state"], "idle")
        self.assertEqual(result["slots"][1]["state"], "busy")

    def test_queued_takes_the_max_across_endpoints(self):
        result = self.api.engine_state(engine(status={"queued": 2}, v1={"concurrency": {"queued": 1}}))
        self.assertEqual(result["queued"], 2)
        result = self.api.engine_state(engine(status={"queued": 0}, v1={"concurrency": {"queued": 3}}))
        self.assertEqual(result["queued"], 3)

    def test_loading_is_waking(self):
        result = self.api.engine_state(engine(v1={"loading": True}))
        self.assertTrue(result["loading"])
        self.assertTrue(result["waking"])

    def test_asleep_with_auto_load_is_waking(self):
        result = self.api.engine_state(engine(v1={"asleep": True, "auto_load": True}))
        self.assertTrue(result["waking"])

    def test_waking_can_be_suppressed(self):
        result = self.api.engine_state(engine(v1={"loading": True}), show_waking=False)
        self.assertFalse(result["waking"])
        self.assertTrue(result["loading"])  # the raw engine state stays visible

    def test_counts_fall_back_to_concurrency_without_rows(self):
        result = self.api.engine_state(engine(v1={"concurrency": {"serving": 3, "running": 1}}))
        self.assertEqual(result["slots"], [])
        self.assertEqual(result["slots_total"], 3)
        self.assertEqual(result["slots_busy"], 1)
        self.assertEqual(result["slots_ready"], 2)

    def test_slots_may_arrive_wrapped_in_a_dict(self):
        result = self.api.engine_state(engine(slots={"slots": [busy_slot(0)]}))
        self.assertEqual(len(result["slots"]), 1)
        self.assertTrue(result["slots"][0]["busy"])

    def test_errors_pass_through(self):
        result = self.api.engine_state(engine(errors=["/status: TimeoutError: x"]))
        self.assertEqual(result["errors"], ["/status: TimeoutError: x"])

    def test_model_prefers_v1_status(self):
        result = self.api.engine_state(engine(status={"model": "a"}, v1={"model": "b"}))
        self.assertEqual(result["model"], "b")

    def test_missing_fields_do_not_raise(self):
        result = self.api.engine_state(engine(slots=[{"id": 0}]))
        slot = result["slots"][0]
        self.assertEqual(slot["state"], "idle")
        self.assertFalse(slot["busy"])
        # Unknown is not 0: a field the server did not supply stays null,
        # so the chip can tell "no number" from a measured 0.
        for field in ("tok_s", "generated", "max_tokens", "prompt_tokens",
                      "prefill_done", "ctx_used", "n_ctx", "reused"):
            self.assertIsNone(slot[field], field)

    def test_explicit_zero_is_preserved_not_null(self):
        row = idle_slot(0, tok_s=0.0, generated=0, max_tokens=0, prompt_tokens=0,
                        prefill_done=0, ctx_used=0, reused=0)
        slot = self.api.engine_state(engine(slots=[row]))["slots"][0]
        self.assertEqual(slot["tok_s"], 0.0)
        self.assertEqual(slot["generated"], 0)
        self.assertEqual(slot["prompt_tokens"], 0)
        self.assertEqual(slot["prefill_done"], 0)

    def test_null_numerics_stay_none(self):
        row = busy_slot(0, tok_s=None, generated=None, prompt_tokens=None,
                        prefill_done=None, reused=None)
        slot = self.api.engine_state(engine(slots=[row]))["slots"][0]
        self.assertIsNone(slot["tok_s"])
        self.assertIsNone(slot["generated"])
        self.assertIsNone(slot["prompt_tokens"])
        self.assertIsNone(slot["prefill_done"])
        self.assertIsNone(slot["reused"])


class EngineStatePayloadTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.api = load_api()

    def setUp(self):
        self._orig_fetch = self.api.fetch_engine
        self.api.resolve_base_url = lambda: "http://127.0.0.1:11434"

    def tearDown(self):
        self.api.fetch_engine = self._orig_fetch

    def test_payload_is_engine_wide_and_session_free(self):
        calls = []

        def fake_fetch(base_url, ttl_ms=300):
            calls.append(base_url)
            return engine(
                slots=[idle_slot(0), idle_slot(1), idle_slot(2)],
                v1={"concurrency": {"serving": 3}, "model": "qwen4-35b-a3b"},
            )

        self.api.fetch_engine = fake_fetch
        result = self.api._engine_state()
        self.assertEqual(calls, ["http://127.0.0.1:11434"])
        self.assertEqual(result["base_url"], "http://127.0.0.1:11434")
        detail = result["detail"]
        self.assertEqual(len(detail["slots"]), 3)
        self.assertEqual(detail["slots_ready"], 3)
        self.assertEqual(detail["model"], "qwen4-35b-a3b")
        # The monitor reports engine state only: no in-flight, cause, or
        # attribution fields survive v0.4.0.
        self.assertNotIn("in_flight", result)
        self.assertNotIn("cause", result)
        self.assertNotIn("cause", detail)
        self.assertNotIn("attributed", result)
        self.assertNotIn("elapsed_ms", result)


class RouterTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.api = load_api()

    def test_router_exposes_the_routes(self):
        router = getattr(self.api, "router", None)
        if router is None:
            self.skipTest("fastapi not available in this interpreter")
        paths = {getattr(route, "path", "") for route in router.routes}
        self.assertIn("/state", paths)
        self.assertIn("/wait-state", paths)  # deprecated alias for older chips
        self.assertIn("/engine", paths)


if __name__ == "__main__":
    unittest.main()