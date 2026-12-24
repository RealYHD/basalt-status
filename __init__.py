"""Basalt Status — agent-side half.

Registers one ``llm_request`` middleware that stamps Basalt's native session
header (``x-session-id``) on provably-Basalt calls, so each conversation
keeps its own slot: warm K/V on the next turn, and unowned traffic yields
owned slots first.

That is the only agent-side behavior. The status chip is fed entirely by the
dashboard backend (``dashboard/plugin_api.py``), which reads Basalt's own
status endpoints — nothing is stamped per call anymore, and the chip never
claims which slot belongs to which session.

Nothing here may raise into a turn: every path fails open, and the
dispatcher runs the middleware on a timeout-bounded worker anyway.
"""

from __future__ import annotations

try:  # loaded as part of the plugin package
    from . import runtime
except ImportError:  # loaded as a loose module
    import runtime  # type: ignore[no-redef]


def register(ctx):
    try:
        ctx.register_middleware("llm_request", runtime.session_affinity_middleware)
    except Exception:
        pass  # fail open: without injection the engine behaves exactly as before