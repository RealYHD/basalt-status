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
from urllib.parse import urlsplit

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


# --------------------------------------------------------------------------
# session-affinity middleware (agent side)
# --------------------------------------------------------------------------
# Basalt natively names conversations: a request carrying its session id (the
# x-session-id header, or session_id in the body) keeps its own slot, so the
# K/V is already there on the next turn and unowned traffic yields owned slots
# first. The llm_request middleware stamps that header for provably-Basalt
# calls only, which (a) keeps each conversation warm and (b) lets the backend
# attribute waits to the asking session's own slot instead of engine-wide
# signals. Everything here fails open: any surprise returns None (pass-through)
# and the call proceeds exactly as before.

SESSION_HEADER = "x-session-id"
# Basalt's built-in session headers (docs/running.md): when one is already set,
# something else names the session — never override it.
_SESSION_HEADERS = frozenset({
    "x-llm-flow-id", "x-claude-code-session-id", "x-session-id",
    "x-session-affinity", "x-grok-conv-id", "x-grok-session-id",
})


def _as_bool(value, default: bool) -> bool:
    if value is None:
        return default
    if isinstance(value, bool):
        return value
    if isinstance(value, str):
        return value.strip().lower() in ("1", "true", "yes", "on")
    return bool(value)


def _setting(key: str, default):
    """``plugins.entries.basalt-status.settings[key]``, fail-open to default."""
    try:
        from hermes_cli.config import load_config_readonly

        cfg = load_config_readonly() or {}
        plugins = cfg.get("plugins") if isinstance(cfg.get("plugins"), dict) else {}
        entries = plugins.get("entries") if isinstance(plugins.get("entries"), dict) else {}
        entry = entries.get("basalt-status") if isinstance(entries.get("basalt-status"), dict) else {}
        settings = entry.get("settings")
        if isinstance(settings, dict) and key in settings:
            return settings[key]
    except Exception:
        pass
    return default


def _engine_key(url: str) -> str:
    """``host:port`` of a base URL with localhost normalized; "" when unusable.

    The path is deliberately ignored (a trailing /v1 is the same engine); the
    port matters (a different port is a different engine)."""
    try:
        parts = urlsplit(str(url or "").strip())
        host = (parts.hostname or "").lower()
        if not host:
            return ""
        if host == "localhost":
            host = "127.0.0.1"
        port = parts.port
        if port is None:
            port = 443 if parts.scheme == "https" else 80
        return f"{host}:{port}"
    except Exception:
        return ""


def session_affinity_middleware(request, session_id="", base_url="", **_kwargs):
    """``llm_request`` middleware: stamp Basalt's native session header.

    Narrow signature (the dispatcher passes declared names plus whatever the
    ``**_kwargs`` absorbs). Returns ``{"request": ...}`` to rewrite, or None
    to pass through. Injects only when the call provably targets the
    configured engine — an empty base_url is never assumed to be Basalt (the
    same rule as the backend's in-flight attribution)."""
    try:
        if not session_id or not isinstance(request, dict):
            return None
        if not _as_bool(_setting("inject_session_id", True), True):
            return None
        engine = _engine_key(_setting("base_url", "http://127.0.0.1:11434"))
        call = _engine_key(base_url)
        if not engine or not call or engine != call:
            return None
        headers = request.get("extra_headers")
        existing = {str(k).lower() for k in headers} if isinstance(headers, dict) else set()
        if existing & _SESSION_HEADERS:
            return None  # another mechanism already names the session
        merged = dict(headers) if isinstance(headers, dict) else {}
        merged[SESSION_HEADER] = str(session_id)
        request["extra_headers"] = merged  # copy-on-write: never mutate a shared dict
        return {"request": request, "source": "basalt-status", "reason": "session affinity"}
    except Exception:
        return None