"""Session-affinity middleware for Basalt-bound provider calls.

Basalt natively names conversations: a request carrying its session id (the
``x-session-id`` header, or ``session_id`` in the body) keeps its own slot, so
the K/V is already there on the next turn and unowned traffic yields owned
slots first. The ``llm_request`` middleware below stamps that header for
provably-Basalt calls only, which keeps each conversation warm.

Everything here fails open: any surprise returns None (pass-through) and the
call proceeds exactly as before. The status chip does not depend on this
module — it is fed entirely by ``dashboard/plugin_api.py`` reading Basalt's
own status endpoints.
"""

from __future__ import annotations

from urllib.parse import urlsplit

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
    configured engine — an empty base_url is never assumed to be Basalt."""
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