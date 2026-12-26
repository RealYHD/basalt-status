"""Basalt Status backend — what is every slot doing right now?

Mounted at ``/api/plugins/basalt-status/`` by the dashboard host. The desktop
half polls ``GET /state`` once per second; this module answers with the live
state of every Basalt slot plus engine-wide numbers:

    slots[]    per-slot readout — id, state (idle / prefill / decoding / …),
               busy flag, tok_s (decode rate), prefill_tok_s (derived live
               prefill rate, null until the first chunk lands), generated/
               max_tokens, prompt/prefill tokens, ctx_used/n_ctx, reused
    queued     requests waiting for a slot (max of /status and concurrency)
    waking     the engine is loading / asleep with auto-load (engine state,
               not a guess about anyone's session)

Design notes
------------
* Self-contained on purpose: the dashboard host imports this file standalone
  (``import_user_code``), so sibling-module imports do not resolve.
* Stateless: three cheap localhost GETs per poll, de-duplicated by a short
  TTL cache. The chip is persistent, so the engine answers on every poll.
* Honest by construction: Basalt does not publish which session owns which
  slot, so the monitor never claims one. It reports each slot's own state —
  what the engine publishes — and nothing else. (The agent-side middleware
  still stamps Basalt's native session header for affinity: each conversation
  keeps its own slot, warm K/V. That is request routing, not display.)
* Fail-open everywhere: Basalt down, one endpoint dead, config missing — the
  answer degrades to what the surviving endpoints support, and the chip shows
  ``basalt unreachable`` only when the engine cannot be read at all.
"""

from __future__ import annotations

import json
import threading
import time
import urllib.request
from typing import Any

try:
    from fastapi import APIRouter

    _FASTAPI = True
except ImportError:  # test environments without fastapi: pure logic stays importable
    APIRouter = None  # type: ignore[assignment]
    _FASTAPI = False

DEFAULT_BASE_URL = "http://127.0.0.1:11434"
_TIMEOUT_S = 2.0


# --------------------------------------------------------------------------
# config
# --------------------------------------------------------------------------

def _config() -> dict:
    """``plugins.entries.basalt-status.settings``, fail-open to defaults."""
    try:
        from hermes_cli.config import load_config_readonly

        cfg = load_config_readonly() or {}
        plugins = cfg.get("plugins") if isinstance(cfg.get("plugins"), dict) else {}
        entries = plugins.get("entries") if isinstance(plugins.get("entries"), dict) else {}
        entry = entries.get("basalt-status") if isinstance(entries.get("basalt-status"), dict) else {}
        settings = entry.get("settings")
        if isinstance(settings, dict):
            return settings
    except Exception:
        pass
    return {}


def _as_bool(value: Any, default: bool) -> bool:
    if value is None:
        return default
    if isinstance(value, bool):
        return value
    if isinstance(value, str):
        return value.strip().lower() in ("1", "true", "yes", "on")
    return bool(value)


def _num(value: Any, default: float = 0.0) -> float:
    try:
        return float(value)
    except (TypeError, ValueError):
        return default


def _num_or_none(value: Any) -> float | None:
    """A number as-is, or ``None`` when the server did not supply one.

    Per-slot fields keep this distinction: a missing / null / non-numeric
    value is *unknown*, not 0. The chip renders unknown as a bare arrow
    and a supplied 0 as ``0 tok/s`` / ``0%`` — collapsing both to 0
    would invent a measurement the engine never made.
    """
    if value is None:
        return None
    try:
        return float(value)
    except (TypeError, ValueError):
        return None


def _int_or_none(value: Any) -> int | None:
    num = _num_or_none(value)
    return int(num) if num is not None else None


def resolve_base_url() -> str:
    url = str(_config().get("base_url") or DEFAULT_BASE_URL).strip().rstrip("/")
    if url.endswith("/v1"):
        url = url[:-3]
    return url or DEFAULT_BASE_URL


# --------------------------------------------------------------------------
# Basalt fetch
# --------------------------------------------------------------------------

def _get_json(url: str) -> Any:
    request = urllib.request.Request(url, headers={"Accept": "application/json"})
    with urllib.request.urlopen(request, timeout=_TIMEOUT_S) as response:
        return json.loads(response.read().decode("utf-8", "replace"))


_cache_lock = threading.Lock()
_cache: dict[str, Any] = {"at": 0.0, "base_url": "", "data": None}


def fetch_engine(base_url: str, ttl_ms: int = 300) -> dict:
    """One de-duplicated read of ``/status`` + ``/v1/status`` + ``/slots``.

    Each endpoint fails open into an empty container plus an error string, so
    a single dead endpoint never blanks the whole readout.
    """
    ttl = max(0.0, _num(ttl_ms, 300) / 1000.0)
    now = time.monotonic()
    with _cache_lock:
        cached = _cache["data"]
        if cached is not None and _cache["base_url"] == base_url and now - _cache["at"] < ttl:
            return cached
    out: dict[str, Any] = {"base_url": base_url, "at": time.time(), "errors": []}
    for key, path in (("status", "/status"), ("v1_status", "/v1/status"), ("slots", "/slots")):
        try:
            out[key] = _get_json(base_url + path)
        except Exception as exc:
            out[key] = [] if key == "slots" else {}
            out["errors"].append(f"{path}: {type(exc).__name__}: {exc}")
    with _cache_lock:
        _cache["at"] = now
        _cache["base_url"] = base_url
        _cache["data"] = out
    return out


# --------------------------------------------------------------------------
# engine state (pure)
# --------------------------------------------------------------------------

def _slot_rows(slots: Any) -> list:
    if isinstance(slots, list):
        return [row for row in slots if isinstance(row, dict)]
    if isinstance(slots, dict) and isinstance(slots.get("slots"), list):
        return [row for row in slots["slots"] if isinstance(row, dict)]
    return []


def _prefill_tok_s(row: dict, state: str, now: float) -> float | None:
    """Live prefill rate for a prefilling slot, or ``None`` when unknowable.

    Basalt publishes no prefill rate on ``/slots``: ``tok_s`` stays ``0.0``
    and ``prompt_ms`` / ``ttft_s`` / ``reused`` stay ``null`` until decoding
    starts, and the only rate it ever publishes (``prompt_per_second`` in
    the request ``timings`` / ``/v1/status`` ``last_timings``) is
    post-hoc, for the last completed request. What ``/slots`` does publish
    live is ``prefill_done`` (advancing in 2048-token chunks) alongside the
    request's ``started`` epoch, so the rate is derived cumulatively as
    ``prefill_done / (now - started)`` — the same mean the server's own
    final ``prompt_per_second`` reports. Stateless: a new request brings a
    new ``started``, so the baseline resets itself. ``None`` for the first
    second or so, while ``prefill_done`` is still ``null``.
    """
    if state not in ("prefill", "prefilling"):
        return None
    raw_done = row.get("prefill_done")
    if raw_done is None:
        return None
    started = row.get("started")
    if started is None:
        return None
    try:
        elapsed = now - float(started)
    except (TypeError, ValueError):
        return None
    if elapsed <= 0:
        return None
    done = _num(raw_done)
    if done <= 0:
        return None
    return done / elapsed


def engine_state(engine: dict, *, show_waking: bool = True, now: float | None = None) -> dict:
    """One engine snapshot → the per-slot readout plus engine-wide numbers.

    Pure apart from the ``now`` default (the wall clock, used only for the
    derived prefill rate; tests pass it explicitly). Slot states are
    Basalt's own words (``idle``, ``prefill``, ``decoding``, …); a missing
    state falls back to busy / idle from ``is_processing``. ``waking`` is
    engine state (loading, or asleep with auto-load), never a claim about
    any session's wait.
    """
    if now is None:
        now = time.time()
    status = engine.get("status") if isinstance(engine.get("status"), dict) else {}
    v1 = engine.get("v1_status") if isinstance(engine.get("v1_status"), dict) else {}
    rows = _slot_rows(engine.get("slots"))
    conc = v1.get("concurrency") if isinstance(v1.get("concurrency"), dict) else {}

    loading = bool(v1.get("loading")) or (bool(v1.get("asleep")) and bool(v1.get("auto_load")))
    queued = int(max(_num(status.get("queued")), _num(conc.get("queued"))))
    processing = [row for row in rows if row.get("is_processing")]

    slots_total = len(rows) or int(_num(conc.get("serving")))
    slots_busy = len(processing) if rows else int(_num(conc.get("running")))

    slots: list[dict[str, Any]] = []
    for row in sorted(rows, key=lambda r: _num(r.get("id"))):
        busy = bool(row.get("is_processing"))
        state = str(row.get("state") or ("busy" if busy else "idle"))
        prefill_rate = _prefill_tok_s(row, state, now)
        slots.append(
            {
                "id": row.get("id") if isinstance(row.get("id"), int) else None,
                "state": state,
                "busy": busy,
                "tok_s": round(tok_s, 1) if (tok_s := _num_or_none(row.get("tok_s"))) is not None else None,
                "prefill_tok_s": round(prefill_rate, 1) if prefill_rate is not None else None,
                "generated": _int_or_none(row.get("generated")),
                "max_tokens": _int_or_none(row.get("max_tokens")),
                "prompt_tokens": _int_or_none(row.get("prompt_tokens")),
                "prefill_done": _int_or_none(row.get("prefill_done")),
                "ctx_used": _int_or_none(row.get("ctx_used")),
                "n_ctx": _int_or_none(row.get("n_ctx")),
                "reused": _int_or_none(row.get("reused")),
            }
        )

    return {
        "slots": slots,
        "queued": queued,
        "serving": int(_num(conc.get("serving"))),
        "running": int(_num(conc.get("running"))),
        "requested": int(_num(conc.get("requested"))),
        "preempted": int(_num(conc.get("preempted"))),
        "loading": loading,
        "waking": bool(loading and show_waking),
        "asleep": bool(v1.get("asleep")),
        "slots_total": slots_total,
        "slots_busy": slots_busy,
        "slots_ready": max(0, slots_total - slots_busy),
        "model": v1.get("model") or status.get("model"),
        "errors": list(engine.get("errors") or []),
    }


def _engine_state() -> dict:
    """The chip's answer: engine state from the configured Basalt, fail-open."""
    cfg = _config()
    base_url = resolve_base_url()
    snapshot = fetch_engine(base_url, ttl_ms=int(_num(cfg.get("cache_ttl_ms"), 300)))
    detail = engine_state(snapshot, show_waking=_as_bool(cfg.get("show_waking"), True))
    return {"base_url": base_url, "detail": detail}


# --------------------------------------------------------------------------
# routes
# --------------------------------------------------------------------------

if _FASTAPI:
    router = APIRouter()

    @router.get("/state")
    def state_route():
        return _engine_state()

    @router.get("/wait-state")
    def wait_state_legacy():
        """Deprecated alias: chip builds before v0.4.0 poll this path (with a
        ``session_id`` query parameter FastAPI simply ignores). Same payload
        as ``/state``; kept so an unreloaded desktop half degrades to the
        plain readiness line instead of vanishing."""
        return _engine_state()

    @router.get("/engine")
    def engine_snapshot():
        cfg = _config()
        base_url = resolve_base_url()
        snapshot = fetch_engine(base_url, ttl_ms=int(_num(cfg.get("cache_ttl_ms"), 300)))
        detail = engine_state(snapshot, show_waking=_as_bool(cfg.get("show_waking"), True))
        return {
            "base_url": base_url,
            "detail": detail,
            "status": snapshot.get("status"),
            "v1_status": snapshot.get("v1_status"),
        }