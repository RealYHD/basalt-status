# Basalt Status

A Hermes desktop plugin that keeps a **persistent** statusbar readout of your
local [Basalt](https://basaltllm.com) inference engine: by default it shows how
many local slots are ready, and while your call waits past a 2 s threshold it
also names **why** the engine is slow — instead of a generic spinner followed
by a sixty-second "waiting on the first stream chunk" notice.

When a turn stalls before the first token, one of four things is usually true, and
each deserves a different message:

| Cause | What Basalt is doing | Chip message |
|-------|----------------------|--------------|
| `queued` | Requests are waiting for a free slot | waiting for slot |
| `restoring` | A slot is reloading cached conversation KV | restoring conversation |
| `reading` | A slot is cold-reading the prompt (prefill) | reading transcript |
| `waking` | The model is loading (sleep / auto-load) | waking model |

The chip itself is always visible: it shows slot readiness (`2/3 local slots
ready · 1 queued`) at all times, and the cause message joins it only while your
call is actually waiting past a 2 s threshold (`waiting for slot · 4s · 2/3
local slots ready`). A warm-cache hit (~1 s TTFT) never triggers a cause
message. The chip is observation only: with the plugin disabled, the agent
behaves exactly as before, and every code path fails open.

## How it works

Two halves ship in one repository and are linked by the plugin id `basalt-status`.

```
[Gargantua — gateway process]                       [Desktop app]
 llm_request middleware: x-session-id header on      focusedSessionId
 Basalt-bound calls (session affinity)                 │
 pre_api_request / post_api_request /                  │ poll ~1 s, always
 api_request_error hooks                               ▼
   → filesystem registry of in-flight calls     statusbar chip (persistent)
     ($HERMES_HOME/plugin-data/basalt-status/)  "2/3 local slots ready · 1 queued"
            │                                 or cause · time · slots
            ▼
 dashboard backend (plugin_api.py)  ◄── REST ── (chip polls)
   GET /api/plugins/basalt-status/wait-state
   GET /api/plugins/basalt-status/engine
   + session→slot attribution (slotmap.json)
            │
            ▼
 Basalt: /status + /v1/status + /slots (3 cheap localhost GETs,
 de-duplicated by a short TTL cache across tabs)
```

- The **agent-side hooks** bracket every provider call with its session id. They
  only stamp a small JSON registry; the dispatcher runs them on a timeout-bounded
  worker, so they can never stall a turn.
- The **agent-side middleware** (`llm_request`) stamps Basalt's native
  `x-session-id` header on provably-Basalt calls, so the engine keeps each
  conversation's own slot (warm K/V) — and unowned traffic yields owned slots
  first. Gated by the proven base-url match; cloud providers are never
  touched; any surprise passes the call through unchanged.
- The **dashboard backend** classifies every poll from the registry and
  Basalt's three status endpoints (de-duplicated by a short TTL cache), and
  answers with slot readiness always, plus the in-flight state of the asked
  session. Since v0.3.0 it also learns a sticky session→slot map
  (`slotmap.json`, cleared on engine restart) and attributes causes to the
  asking session's own slot row when the evidence is strong.
- The **desktop half** is a dumb renderer: it polls once per second, always,
  and draws whatever the backend says. It never touches the transcript, never
  edits Hermes source, and hides itself on any error.

### Classification signals

| Cause | Engine signals used |
|-------|---------------------|
| `waking` | `/v1/status.loading`, or `asleep` + `auto_load` |
| `queued` | `/status.queued`, `/v1/status.concurrency.queued` |
| `restoring` | A processing slot with `generated == 0` and `tok_s == 0` (reading) whose per-slot `hit.vram/peer/cpu` ratio ≥ 0.25, or `reused > 0`, or a conversation-cache disk read (`pass_counts.file_reads > 0`) |
| `reading` | Same reading slot with no cache involvement; `detail.prefill_ratio` reports `prefill_done / prompt_tokens` |
| none | Every slot generating (first token is flowing), or the engine idle |

### Per-session attribution (v0.3.0)

Once the backend has learned which slot belongs to the asked session
(session affinity keeps it stable), the cause is read from **that slot's
row** instead of engine-wide signals:

| Own slot state | Cause |
|----------------|-------|
| decoding with output | none — your tokens are already flowing, whatever other slots do |
| prefilling, per-slot cache signal (`reused > 0`, hit ratio ≥ 0.25) | `restoring` |
| prefilling, no cache signal | `reading` |
| idle while your call is in flight, with a visible queue or preemption | `queued` |
| idle, nothing visible | none (a mysterious gap is not guessed at) |

Until the map converges — or when the row's model contradicts the call's —
classification falls back to the engine-wide heuristic above. The learned map
is per-session sticky and cleared wholesale on engine restart.

## Install

The repository root **is** the plugin directory.

### Gateway side (where Hermes runs)

```sh
hermes plugins install RealYHD/basalt-status
hermes plugins enable basalt-status
```

Or manually: copy the repository (excluding `.git` and `tests`) to
`~/.hermes/plugins/basalt-status/`, then add `basalt-status` to `plugins.enabled`
in `~/.hermes/config.yaml` (or run `hermes plugins enable basalt-status`).

The Python backend is only imported once the plugin is in `plugins.enabled`.

### Desktop side (where the Hermes desktop app runs)

The plugin ships as a *unified package*: `desktop/plugin.js` inside the plugin
directory is the desktop half.

- **Same machine** (desktop app reads the same Hermes home as the gateway):
  nothing extra — install the plugin as above.
- **Split machine** (e.g. desktop app on Windows, gateway on a server): copy
  `desktop/plugin.js` to the desktop app's Hermes home:
  `<hermes home>/desktop-plugins/basalt-status/plugin.js` (the folder name must
  match the plugin id). Then run "Reload desktop plugins" from the app's ⌘K
  menu, or restart the app. `hermes doctor` prints the active home if unsure.

Whichever machine the app runs on, check **Settings → Plugins** after
installing: the desktop half has a per-device enable toggle there, separate
from the gateway's `plugins.enabled`. A plugin that is enabled on the gateway
but toggled off in the app stays invisible in the UI.

The desktop half reaches the backend through `ctx.rest`, which is scoped to
`/api/plugins/basalt-status/` by construction — no URLs to configure.

## Configuration

Under `plugins.entries.basalt-status.settings` in `config.yaml`:

| Key | Type | Default | Meaning |
|-----|------|---------|---------|
| `base_url` | string | `http://127.0.0.1:11434` | Basalt server base URL (a trailing `/v1` is tolerated) |
| `show_waking` | boolean | `true` | Report a loading/asleep model as a cause |
| `cache_ttl_ms` | integer | `300` | De-duplication window for Basalt status fetches |
| `inject_session_id` | boolean | `true` | Stamp `x-session-id` on Basalt-bound calls (session affinity + attributable waits) |

The chip's show-after threshold (2000 ms) and poll interval (1000 ms) are
constants in `desktop/plugin.js`.

## Endpoints

| Route | Returns |
|-------|---------|
| `GET /api/plugins/basalt-status/wait-state?session_id=…` | `{in_flight, cause, elapsed_ms, attributed, slot, detail, errors}` for one session — `detail` always carries engine status, including `slots_total` / `slots_busy` / `slots_ready`; `attributed`/`slot` report whether the cause was read from the session's own slot |
| `GET /api/plugins/basalt-status/engine` | The raw classified engine snapshot, for debugging |

## Caveats

- **Attribution converges; it does not arrive instantly.** Per-session
  attribution (above) needs one strong-evidence observation before the
  session→slot map is learned; until then — and whenever the mapped row
  cannot be trusted — the engine-wide heuristic applies. Basalt's queue
  numbers are server-wide, so during that window another client's queue can
  still surface as your contention. The map is sticky (affinity keeps your
  slot) and resets on engine restart.
- **Cache signals are ratios, not per-request counters.** The `restoring`
  threshold (hit ratio ≥ 0.25) is a judgment call, tunable in one place.
- **Cross-machine desktop.** The desktop app polls the gateway it is connected
  to; verify the chip appears when the app connects to a remote gateway. If it
  does not, check that the plugin is enabled on the gateway side and that the
  desktop half was reloaded.
- Basalt releases roughly weekly with breaking flag changes; this plugin reads
  only stable status endpoints (`/status`, `/v1/status`, `/slots`, `/health`).

## Roadmap

1. Deterministic attribution: if Basalt exposes the owning session on
   `/slots` rows, the learned session→slot map becomes a direct read.
2. Prefill progress percentage in the chip (from per-slot `prefill_done`).
3. Surface the same classification in the TUI.

## Development

```sh
python -m unittest discover -s tests -v   # stdlib unittest, no network needed
```

The backend module is loaded by the dashboard host as a standalone file, so it
stays self-contained (stdlib + FastAPI, which the host provides). Tests load it
the same way. The desktop half is plain ESM loaded uncompiled; syntax-check it
with `node --check` after copying to a `.mjs` file.

See [WORKFLOW.md](WORKFLOW.md) for the git flow branching model, commit
conventions, and release checklist.

## Author and license

Created by Harrison Deng, with Murphy Gargantua as co-author.
Released under the MIT License — see [LICENSE](LICENSE).