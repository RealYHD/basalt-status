"""Filesystem-backed registry of in-flight provider calls.

The agent-side hooks (``__init__.py``) stamp call start/end here; the
dashboard backend (``dashboard/plugin_api.py``) reads it to answer the
desktop chip. The registry is a small JSON file rather than module state
because the two halves are imported as separate modules and may not share
an interpreter (isolation-host mode).

Storage: ``$HERMES_HOME/plugin-data/basalt-status/inflight.json`` — a JSON
object mapping ``session_id`` to a stamp. Writes are atomic (tmp + rename)
and every path fails open: a lost stamp only hides the chip for one call,
it can never break a turn.
"""

from __future__ import annotations

import json
import os
import time
from pathlib import Path

MAX_AGE_S = 600.0
_RELATIVE = ("plugin-data", "basalt-status")
_FILENAME = "inflight.json"


def state_path() -> Path:
    """Registry file location. Reads ``HERMES_HOME`` per call so tests (and
    profile switches) can redirect it."""
    home = os.environ.get("HERMES_HOME") or str(Path.home() / ".hermes")
    return Path(home).joinpath(*_RELATIVE, _FILENAME)


def _read() -> dict:
    try:
        raw = json.loads(state_path().read_text(encoding="utf-8"))
    except Exception:
        return {}
    return raw if isinstance(raw, dict) else {}


def _write(state: dict) -> None:
    try:
        path = state_path()
        path.parent.mkdir(parents=True, exist_ok=True)
        tmp = path.with_suffix(".tmp")
        tmp.write_text(json.dumps(state), encoding="utf-8")
        tmp.replace(path)
    except Exception:
        pass  # fail open


def _age(entry) -> float:
    try:
        return time.time() - float(entry.get("started_at") or 0)
    except (TypeError, ValueError):
        return float("inf")


def _prune(state: dict) -> dict:
    """Drop entries older than ``MAX_AGE_S`` — a crashed turn must not pin
    the chip on forever."""
    return {
        session_id: entry
        for session_id, entry in state.items()
        if isinstance(entry, dict) and _age(entry) <= MAX_AGE_S
    }


def note_call_start(
    session_id: str,
    *,
    api_request_id: str = "",
    turn_id: str = "",
    model: str = "",
    base_url: str = "",
) -> None:
    """Stamp the start of a provider call for ``session_id`` (``pre_api_request``)."""
    if not session_id:
        return
    state = _prune(_read())
    state[session_id] = {
        "api_request_id": api_request_id,
        "turn_id": turn_id,
        "model": model,
        "base_url": base_url,
        "started_at": time.time(),
    }
    _write(state)


def note_call_end(session_id: str, *, api_request_id: str = "") -> None:
    """Clear the stamp for a finished (or failed) call (``post_api_request`` /
    ``api_request_error``). A stamp belonging to a *newer* request id is left
    alone, so an out-of-order end cannot delete a live call."""
    if not session_id:
        return
    state = _read()
    entry = state.get(session_id)
    if not isinstance(entry, dict):
        return
    existing = entry.get("api_request_id") or ""
    if api_request_id and existing and existing != api_request_id:
        return
    state.pop(session_id, None)
    _write(state)


def inflight() -> dict:
    """Snapshot of currently in-flight calls, pruned of stale entries."""
    return _prune(_read())