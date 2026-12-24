"""Unit tests for the session-affinity llm_request middleware (runtime.py).

The middleware stamps Basalt's native session header on provably-Basalt
calls so the engine keeps each conversation's slot. It runs inside the agent
loop on every provider call: these tests pin its gating (empty session,
foreign/empty base_url, existing session headers, config toggle) and its
fail-open shape (anything surprising returns None = pass-through).
"""

from __future__ import annotations

import importlib.util
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
RUNTIME_PATH = ROOT / "runtime.py"


def load_runtime():
    spec = importlib.util.spec_from_file_location("basalt_status_runtime_mw_test", RUNTIME_PATH)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


BASE = "http://127.0.0.1:11434"


class MiddlewareTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.rt = load_runtime()

    def call(self, request=None, session_id="sess-1", base_url=BASE + "/v1"):
        return self.rt.session_affinity_middleware(
            request if request is not None else {}, session_id=session_id, base_url=base_url
        )

    def test_injects_header_on_match(self):
        out = self.call(base_url="http://localhost:11434/v1")
        self.assertIsNotNone(out)
        self.assertEqual(out["request"]["extra_headers"]["x-session-id"], "sess-1")
        self.assertEqual(out["source"], "basalt-status")
        self.assertTrue(out["reason"])

    def test_injects_when_bare_host_no_suffix(self):
        out = self.call(base_url="http://127.0.0.1:11434")
        self.assertIsNotNone(out)

    def test_no_inject_without_session(self):
        self.assertIsNone(self.call(session_id=""))

    def test_no_inject_with_empty_base_url(self):
        # Never assume a call with an unset base_url is Basalt (cloud safety).
        self.assertIsNone(self.call(base_url=""))

    def test_no_inject_for_foreign_engine(self):
        self.assertIsNone(self.call(base_url="http://127.0.0.1:11435/v1"))
        self.assertIsNone(self.call(base_url="https://api.example.com/v1"))

    def test_no_inject_over_existing_session_header(self):
        req = {"extra_headers": {"x-session-id": "someone-else"}}
        self.assertIsNone(self.call(request=req))
        self.assertIsNone(self.call(request={"extra_headers": {"x-llm-flow-id": "f1"}}))

    def test_preserves_other_headers(self):
        req = {"extra_headers": {"x-custom": "keep"}}
        out = self.call(request=req)
        self.assertEqual(out["request"]["extra_headers"]["x-custom"], "keep")
        self.assertEqual(out["request"]["extra_headers"]["x-session-id"], "sess-1")

    def test_does_not_mutate_shared_header_dict(self):
        shared = {"x-custom": "keep"}
        self.call(request={"extra_headers": shared})
        self.assertEqual(shared, {"x-custom": "keep"})  # copy-on-write, never in-place

    def test_no_inject_when_disabled(self):
        original = self.rt._setting
        self.rt._setting = lambda key, default=False: False if key == "inject_session_id" else default
        try:
            self.assertIsNone(self.call())
        finally:
            self.rt._setting = original

    def test_non_dict_request_passes_through(self):
        self.assertIsNone(self.rt.session_affinity_middleware("not-a-dict", session_id="s", base_url=BASE))

    def test_setting_defaults_without_hermes_cli(self):
        # Test env has no hermes_cli.config: _setting must fail open to defaults.
        self.assertIs(self.rt._setting("inject_session_id", True), True)
        self.assertEqual(self.rt._setting("base_url", "x"), "x")


class EngineKeyTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.rt = load_runtime()

    def test_localhost_normalizes(self):
        self.assertEqual(self.rt._engine_key("http://localhost:11434"), "127.0.0.1:11434")
        self.assertEqual(self.rt._engine_key("http://127.0.0.1:11434"), "127.0.0.1:11434")

    def test_default_port_inferred(self):
        self.assertEqual(self.rt._engine_key("http://localhost"), "127.0.0.1:80")

    def test_unusable(self):
        self.assertEqual(self.rt._engine_key(""), "")
        self.assertEqual(self.rt._engine_key(None), "")


if __name__ == "__main__":
    unittest.main()