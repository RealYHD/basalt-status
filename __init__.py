"""Basalt Status — agent-side half.

Registers the three per-call API hooks that bracket every provider request
with its session id, plus one ``llm_request`` middleware that stamps
Basalt's native session header on provably-Basalt calls (session affinity:
each conversation keeps its own slot — warm K/V, attributable waits).
The hooks only stamp a small filesystem registry (:mod:`runtime`); all
classification happens in the dashboard backend (``dashboard/plugin_api.py``),
which the desktop status chip polls.

Nothing here may raise into a turn: every path fails open, and the
dispatcher runs these hooks on a timeout-bounded worker anyway.
"""

from __future__ import annotations

try:  # loaded as part of the plugin package
    from . import runtime
except ImportError:  # loaded as a loose module
    import runtime  # type: ignore[no-redef]


def _pre_api_request(**kwargs):
    try:
        runtime.note_call_start(
            kwargs.get("session_id") or "",
            api_request_id=kwargs.get("api_request_id") or "",
            turn_id=kwargs.get("turn_id") or "",
            model=kwargs.get("model") or "",
            base_url=kwargs.get("base_url") or "",
        )
    except Exception:
        pass  # fail open: a lost stamp only hides the chip for one call


def _post_api_request(**kwargs):
    try:
        runtime.note_call_end(
            kwargs.get("session_id") or "",
            api_request_id=kwargs.get("api_request_id") or "",
        )
    except Exception:
        pass


def _api_request_error(**kwargs):
    # A failed call still ends its wait window; clear the stamp so the chip
    # does not linger on a dead request.
    _post_api_request(**kwargs)


def register(ctx):
    ctx.register_hook("pre_api_request", _pre_api_request)
    ctx.register_hook("post_api_request", _post_api_request)
    ctx.register_hook("api_request_error", _api_request_error)
    try:
        ctx.register_middleware("llm_request", runtime.session_affinity_middleware)
    except Exception:
        pass  # fail open: without injection the chip still works (heuristic mode)