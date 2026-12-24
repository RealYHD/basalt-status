"""Basalt Status backend — why is the engine slow right now?

Mounted at ``/api/plugins/basalt-status/`` by the dashboard host. The desktop
half polls ``GET /wait-state?session_id=…`` while its focused turn is busy;
this module answers whether that session has a provider call in flight (from
the filesystem registry the agent-side hooks stamp) and, if so, classifies
what the local Basalt engine is doing about it:

    queued      requests are waiting for a slot      → "waiting for slot"
    restoring   a slot is reloading cached KV       → "restoring conversation"
    reading     a slot is cold-reading the prompt   → "reading transcript"
    waking      the model is loading                → "waking model" (optional)
    null        nothing slow observed               → cause hidden, slot line persists

Design notes
------------
* Self-contained on purpose: the dashboard host imports this file standalone
  (``import_user_code``), so sibling-module imports do not resolve. The small
  amount of logic shared with ``runtime.py`` (the registry path) is
  deliberately duplicated rather than imported.
* Stateless: three cheap localhost GETs per poll, de-duplicated by a short
  TTL cache. The chip is persistent, so the engine answers slot readiness on
  every poll — even when no call is in flight.
* Attribution is per-session since v0.3.0. The agent-side ``llm_request``
  middleware stamps Basalt's native session header, so each conversation
  keeps its own slot; the backend learns the session→slot map
  (``slotmap.json``) and classifies from the asking session's own row — its
  decoding state means tokens are already flowing (no cause, whatever other
  slots do), and its prefill decides reading vs restoring from per-slot
  signals only. Until the map converges, or when the row cannot be trusted,
  classification falls back to the engine-wide heuristic (Basalt's queue
  numbers are server-wide and its status endpoints describe the most recent
  request, not yours).
* Fail-open everywhere: Basalt down, registry unreadable, config missing —
  the answer degrades to ``cause: null`` and the chip hides.
"""

from __future__ import annotations

import json
import os
import threading
import time
import urllib.request
from pathlib import Path
from typing import Any, Optional
from urllib.parse import urlsplit, urlunsplit

try:
    from fastapi import APIRouter, Query

    _FASTAPI = True
except ImportError:  # test environments without fastapi: pure logic stays importable
    APIRouter = None  # type: ignore[assignment]
    _FASTAPI = False

DEFAULT_BASE_URL = "http://127.0.0.1:11434"
_TIMEOUT_S = 2.0
MAX_AGE_S = 600.0
_CACHE_HIT_RATIO = 0.25
_REGISTRY_RELATIVE = ("plugin-data", "basalt-status", "inflight.json")
_SLOTMAP_RELATIVE = ("plugin-data", "basalt-status", "slotmap.json")
SLOTMAP_MAX = 64
LEARN_WINDOW_S = 30.0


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


def resolve_base_url() -> str:
    url = str(_config().get("base_url") or DEFAULT_BASE_URL).strip().rstrip("/")
    if url.endswith("/v1"):
        url = url[:-3]
    return url or DEFAULT_BASE_URL


# --------------------------------------------------------------------------
# in-flight registry (read side; the write side lives in runtime.py)
# --------------------------------------------------------------------------

def state_path() -> Path:
    home = os.environ.get("HERMES_HOME") or str(Path.home() / ".hermes")
    return Path(home).joinpath(*_REGISTRY_RELATIVE)


def _inflight_for(session_id: str) -> Optional[dict]:
    """The stamp for ``session_id``, or None when absent/stale/unreadable."""
    if not session_id:
        return None
    try:
        raw = json.loads(state_path().read_text(encoding="utf-8"))
    except Exception:
        return None
    if not isinstance(raw, dict):
        return None
    entry = raw.get(session_id)
    if not isinstance(entry, dict):
        return None
    if time.time() - _num(entry.get("started_at")) > MAX_AGE_S:
        return None
    return entry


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
    a single dead endpoint never blanks the whole classification.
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
# classification (pure)
# --------------------------------------------------------------------------

def _norm_base(url: str) -> str:
    """Normalize a base URL for comparison: localhost == 127.0.0.1, no /v1,
    no trailing slash."""
    parts = urlsplit(str(url or "").strip())
    if not parts.netloc:
        return ""
    netloc = parts.netloc
    if netloc == "localhost" or netloc.startswith("localhost:"):
        netloc = "127.0.0.1" + netloc[len("localhost"):]
    path = parts.path.rstrip("/")
    if path.endswith("/v1"):
        path = path[:-3]
    return urlunsplit((parts.scheme or "http", netloc, path, "", ""))


def _slot_rows(slots: Any) -> list:
    if isinstance(slots, list):
        return [row for row in slots if isinstance(row, dict)]
    if isinstance(slots, dict) and isinstance(slots.get("slots"), list):
        return [row for row in slots["slots"] if isinstance(row, dict)]
    return []


def _cache_involved(reading: list, status: dict) -> bool:
    """True when a reading slot is being served (at least partly) from cache:
    a per-slot hit ratio above the threshold, reused tokens, or a
    conversation-cache disk read observed on the engine."""
    for row in reading:
        if _num(row.get("reused")) > 0:
            return True
        hit = row.get("hit") if isinstance(row.get("hit"), dict) else {}
        if max(_num(hit.get("vram")), _num(hit.get("peer")), _num(hit.get("cpu"))) >= _CACHE_HIT_RATIO:
            return True
    pass_counts = status.get("pass_counts") if isinstance(status.get("pass_counts"), dict) else {}
    return _num(pass_counts.get("file_reads")) > 0


def classify(engine: dict, *, show_waking: bool = True) -> dict:
    """Classify one engine snapshot. Pure: no I/O, no clock.

    Returns ``{"cause": str | None, "detail": dict}``. Cause priority:
    waking → queued → restoring/reading. Generating slots and idle engines
    produce no cause (the wait is effectively over, or nothing is slow).
    """
    status = engine.get("status") if isinstance(engine.get("status"), dict) else {}
    v1 = engine.get("v1_status") if isinstance(engine.get("v1_status"), dict) else {}
    rows = _slot_rows(engine.get("slots"))
    conc = v1.get("concurrency") if isinstance(v1.get("concurrency"), dict) else {}
    activity = v1.get("activity") if isinstance(v1.get("activity"), dict) else {}

    loading = bool(v1.get("loading")) or (bool(v1.get("asleep")) and bool(v1.get("auto_load")))
    queued = int(max(_num(status.get("queued")), _num(conc.get("queued"))))
    processing = [row for row in rows if row.get("is_processing")]
    reading = [row for row in processing if _num(row.get("generated")) == 0 and _num(row.get("tok_s")) == 0]
    generating = [
        row for row in processing
        if _num(row.get("generated")) > 0 or _num(row.get("tok_s")) > 0
    ]

    slots_total = len(rows) or int(_num(conc.get("serving")))
    slots_busy = len(processing) if rows else int(_num(conc.get("running")))
    detail: dict[str, Any] = {
        "queued": queued,
        "serving": int(_num(conc.get("serving"))),
        "running": int(_num(conc.get("running"))),
        "requested": int(_num(conc.get("requested"))),
        "preempted": int(_num(conc.get("preempted"))),
        "loading": loading,
        "asleep": bool(v1.get("asleep")),
        "engine_in_flight": int(_num(activity.get("in_flight"))),
        "slots_total": slots_total,
        "slots_busy": slots_busy,
        "slots_ready": max(0, slots_total - slots_busy),
        "reading_slots": len(reading),
        "generating_slots": len(generating),
        "model": v1.get("model") or status.get("model"),
        "errors": list(engine.get("errors") or []),
    }

    cause: Optional[str] = None
    if loading and show_waking:
        cause = "waking"
    elif queued > 0:
        cause = "queued"
    elif reading:
        cause = "restoring" if _cache_involved(reading, status) else "reading"
        prompt_tokens = _num(reading[0].get("prompt_tokens"))
        if prompt_tokens > 0:
            detail["prefill_ratio"] = round(
                min(1.0, _num(reading[0].get("prefill_done")) / prompt_tokens), 3
            )

    return {"cause": cause, "detail": detail}


# --------------------------------------------------------------------------
# session→slot attribution (v0.3.0)
# --------------------------------------------------------------------------

def slotmap_path() -> Path:
    home = os.environ.get("HERMES_HOME") or str(Path.home() / ".hermes")
    return Path(home).joinpath(*_SLOTMAP_RELATIVE)


def _read_slotmap() -> dict:
    try:
        raw = json.loads(slotmap_path().read_text(encoding="utf-8"))
    except Exception:
        return {}
    return raw if isinstance(raw, dict) else {}


def _write_slotmap(state: dict) -> None:
    try:
        path = slotmap_path()
        path.parent.mkdir(parents=True, exist_ok=True)
        tmp = path.with_suffix(".tmp")
        tmp.write_text(json.dumps(state), encoding="utf-8")
        tmp.replace(path)
    except Exception:
        pass  # fail open


def load_slot_map(engine_started: float) -> dict:
    """The session→slot map, cleared when the engine restarted (slot ownership
    does not survive it). An unknown generation (0) keeps the stored map — a
    transient ``/v1/status`` failure must not wipe learned state. Prunes the
    oldest entries past ``SLOTMAP_MAX``."""
    state = _read_slotmap()
    stored = state.get("engine_started")
    mapping = state.get("map") if isinstance(state.get("map"), dict) else {}
    try:
        current = float(engine_started)
    except (TypeError, ValueError):
        current = 0.0
    if current <= 0:
        return {"engine_started": stored if isinstance(stored, (int, float)) else 0.0, "map": mapping}
    if not isinstance(stored, (int, float)) or stored != current:
        return {"engine_started": current, "map": {}}
    if len(mapping) > SLOTMAP_MAX:
        ordered = sorted(
            mapping.items(),
            key=lambda kv: _num(kv[1].get("since")) if isinstance(kv[1], dict) else 0.0,
        )
        mapping = dict(ordered[-SLOTMAP_MAX:])
    return {"engine_started": current, "map": mapping}


def _row_cache_involved(row: dict) -> bool:
    """Per-slot cache signals only. In attributed mode the engine-wide
    ``file_reads`` counter must not flip the asking session's cause."""
    if _num(row.get("reused")) > 0:
        return True
    hit = row.get("hit") if isinstance(row.get("hit"), dict) else {}
    return max(_num(hit.get("vram")), _num(hit.get("peer")), _num(hit.get("cpu"))) >= _CACHE_HIT_RATIO


def classify_attributed(row: dict, engine: dict, *, show_waking: bool = True) -> Optional[str]:
    """Cause from the asking session's own slot row. Pure: no I/O, no clock.

    The row decides everything except model wake (engine-level, unambiguous)
    and the idle-slot queue/preemption waits. Decoding with output means the
    session's tokens are already flowing — no cause, whatever other slots do.
    """
    v1 = engine.get("v1_status") if isinstance(engine.get("v1_status"), dict) else {}
    status = engine.get("status") if isinstance(engine.get("status"), dict) else {}
    conc = v1.get("concurrency") if isinstance(v1.get("concurrency"), dict) else {}

    loading = bool(v1.get("loading")) or (bool(v1.get("asleep")) and bool(v1.get("auto_load")))
    if loading and show_waking:
        return "waking"
    if row.get("is_processing"):
        if _num(row.get("generated")) > 0 or _num(row.get("tok_s")) > 0:
            return None  # generating — the wait is effectively over
        return "restoring" if _row_cache_involved(row) else "reading"
    # Own slot idle while the call is in flight: the request waits for engine
    # resources. A visible queue or preemption is the honest "waiting for
    # slot"; anything else is too mysterious a gap to name.
    queued = int(max(_num(status.get("queued")), _num(conc.get("queued"))))
    if queued > 0 or int(_num(conc.get("preempted"))) > 0:
        return "queued"
    return None


def _row_trusted(row: Optional[dict], stamp_model: str) -> bool:
    """A slot row may be used for attribution when its model matches the
    stamp's (either side empty = no contradiction known)."""
    if row is None:
        return False
    row_model = str(row.get("model") or "")
    return not stamp_model or not row_model or stamp_model == row_model


def _maybe_learn(mapping: dict, session_id: str, stamp: dict, engine: dict):
    """Record session→slot when the evidence is strong: ``/status.slot`` points
    at a processing row whose start time sits inside the call's window and
    whose model matches the stamp's. Returns ``(slot, row)`` or ``None``.

    Sticky by design — Basalt affinity keeps a conversation's slot — and
    cleared wholesale on engine restart by :func:`load_slot_map`.
    """
    status = engine.get("status") if isinstance(engine.get("status"), dict) else {}
    slot = status.get("slot")
    if not isinstance(slot, int) or isinstance(slot, bool):
        return None
    row = next((r for r in _slot_rows(engine.get("slots")) if r.get("id") == slot), None)
    if row is None or not row.get("is_processing"):
        return None
    if not _row_trusted(row, str(stamp.get("model") or "")):
        return None
    started = _num(row.get("started"))
    stamp_at = _num(stamp.get("started_at"))
    if not started or not stamp_at or abs(started - stamp_at) > LEARN_WINDOW_S:
        return None
    mapping[session_id] = {"slot": slot, "since": time.time()}
    return slot, row


# --------------------------------------------------------------------------
# routes
# --------------------------------------------------------------------------

def _wait_state(session_id: str) -> dict:
    """Full answer for one session: engine status always, in-flight stamp when present.

    The chip is persistent, so every poll answers with slot readiness even when
    no call is in flight; ``in_flight``/``elapsed_ms`` gate the cause message.
    """
    entry = _inflight_for(session_id)
    cfg = _config()
    base_url = resolve_base_url()
    snapshot = fetch_engine(base_url, ttl_ms=int(_num(cfg.get("cache_ttl_ms"), 300)))
    result = classify(snapshot, show_waking=_as_bool(cfg.get("show_waking"), True))
    in_flight = False
    if entry is not None:
        # Count only calls that provably went to the configured Basalt engine:
        # an empty or missing base_url is never assumed to be Basalt (a cloud
        # call with an unset base_url must not inherit Basalt's cause messages).
        call_base = _norm_base(entry.get("base_url") or "")
        engine_base = _norm_base(base_url)
        if call_base and engine_base and call_base == engine_base:
            in_flight = True
    result["in_flight"] = in_flight
    result["elapsed_ms"] = (
        max(0, int((time.time() - _num(entry.get("started_at"))) * 1000)) if in_flight else None
    )
    result["session_id"] = session_id
    result["attributed"] = False
    result["slot"] = None
    if in_flight and entry is not None:
        v1 = snapshot.get("v1_status") if isinstance(snapshot.get("v1_status"), dict) else {}
        engine_started = _num(v1.get("started"))
        smap = load_slot_map(engine_started)
        mapping = smap["map"]
        show_waking = _as_bool(cfg.get("show_waking"), True)
        rows = _slot_rows(snapshot.get("slots"))
        stamp_model = str(entry.get("model") or "")
        mapped = mapping.get(session_id)
        mapped = mapped if isinstance(mapped, dict) else None
        slot_no = mapped.get("slot") if mapped and isinstance(mapped.get("slot"), int) else None
        row = next((r for r in rows if r.get("id") == slot_no), None) if slot_no is not None else None
        if mapped is not None and row is None:
            mapping.pop(session_id, None)  # stale slot id: forget it, re-learn below
        if row is None and session_id not in mapping:
            learned = _maybe_learn(mapping, session_id, entry, snapshot)
            if learned is not None:
                slot_no, row = learned
                if engine_started > 0:
                    ordered = sorted(
                        mapping.items(),
                        key=lambda kv: _num(kv[1].get("since")) if isinstance(kv[1], dict) else 0.0,
                    )
                    _write_slotmap({"engine_started": engine_started, "map": dict(ordered[-SLOTMAP_MAX:])})
        if row is not None and _row_trusted(row, stamp_model):
            result["cause"] = classify_attributed(row, snapshot, show_waking=show_waking)
            result["attributed"] = True
            result["slot"] = row.get("id")
    return result


if _FASTAPI:
    router = APIRouter()

    @router.get("/wait-state")
    def wait_state(session_id: str = Query(default="")):
        return _wait_state(session_id)

    @router.get("/engine")
    def engine_snapshot():
        cfg = _config()
        base_url = resolve_base_url()
        snapshot = fetch_engine(base_url, ttl_ms=int(_num(cfg.get("cache_ttl_ms"), 300)))
        result = classify(snapshot, show_waking=_as_bool(cfg.get("show_waking"), True))
        return {
            "base_url": base_url,
            "cause": result["cause"],
            "detail": result["detail"],
            "status": snapshot.get("status"),
            "v1_status": snapshot.get("v1_status"),
        }