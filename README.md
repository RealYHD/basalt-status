# Basalt Status

A Hermes desktop plugin that keeps a **persistent** statusbar monitor of your
local [Basalt](https://basaltllm.com) inference engine: it shows the **live
state of every slot** — `idle · prefilling · idle`, plus `· 1 queued` when
requests wait — with the model and per-slot detail in the tooltip.

The monitor is honest by design: Basalt does not publish which session owns
which slot, so the chip never claims one. It reports exactly what the engine
publishes about each slot, and nothing more. (Earlier versions tried to name
*why* your call was waiting with cause messages; v0.4.0 removed that —
attribution had to be inferred, and inference was wrong enough to matter.)

The chip is observation only: with the plugin disabled, the agent behaves
exactly as before, and every code path fails open.

## What the chip shows

| Engine condition | Chip |
|------------------|------|
| Every slot idle | `idle · idle · idle` |
| A slot is working | `idle · prefilling · idle`, `idle · decoding · idle`, … |
| Requests waiting for a slot | `… · 1 queued` |
| Model loading (sleep / auto-load) | `waking model` (toggle: `show_waking`) |
| Engine cannot be read | `basalt unreachable` |

The hover tooltip carries the detail: per-slot state, tok/s, generated / max
tokens (or prefill progress while prefilling), context usage, plus queue
depth and the model name.

## How it works

Two halves ship in one repository and are linked by the plugin id `basalt-status`.

```
[Gargantua — gateway process]                       [Desktop app]
 llm_request middleware: x-session-id header on      │
 Basalt-bound calls (session affinity → warm K/V)    │ poll ~1 s, always
                                                     ▼
 dashboard backend (plugin_api.py)  ◄── REST ── statusbar chip (persistent)
   GET /api/plugins/basalt-status/state               "idle · decoding · idle · 1 queued"
   GET /api/plugins/basalt-status/engine                      │ hover
            │                                                 ▼
            ▼                                        per-slot tooltip detail
 Basalt: /status + /v1/status + /slots (3 cheap localhost GETs,
 de-duplicated by a short TTL cache across tabs)
```

- The **agent-side middleware** (`llm_request`) stamps Basalt's native
  `x-session-id` header on provably-Basalt calls, so the engine keeps each
  conversation's own slot (warm K/V) — and unowned traffic yields owned
  slots first. Gated by the proven base-url match; cloud providers are never
  touched; any surprise passes the call through unchanged. This is request
  routing for warmth, not display: the chip never reads it back.
- The **dashboard backend** reads Basalt's three status endpoints on every
  poll (de-duplicated by a short TTL cache) and answers with the per-slot
  readout. Pure and stateless: no registry, no learned state, no clock.
- The **desktop half** is a dumb renderer: it polls once per second, always,
  and draws whatever the backend says. It never touches the transcript, never
  edits Hermes source, and hides itself on any error.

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
| `show_waking` | boolean | `true` | Show the engine as `waking model` while it loads or sleeps with auto-load |
| `cache_ttl_ms` | integer | `300` | De-duplication window for Basalt status fetches |
| `inject_session_id` | boolean | `true` | Stamp `x-session-id` on provably-Basalt calls (session affinity → warm K/V) |

The poll interval (1000 ms) is a constant in `desktop/plugin.js`.

## Endpoints

| Route | Returns |
|-------|---------|
| `GET /api/plugins/basalt-status/state` | `{base_url, detail}` — `detail.slots` is the per-slot readout (id, state, busy, tok/s, generated/max tokens, prompt/prefill tokens, ctx_used/n_ctx, reused); plus `queued`, `slots_total` / `slots_busy` / `slots_ready`, `waking`, `model`, `errors` |
| `GET /api/plugins/basalt-status/wait-state` | Deprecated alias of `/state`, kept so chip builds before v0.4.0 degrade to the plain readiness line instead of vanishing |
| `GET /api/plugins/basalt-status/engine` | The raw engine snapshot plus the readout, for debugging |

## Caveats

- **The monitor reports engine state, not session state.** Basalt does not
  expose the session↔slot binding (no owner field on `/slots` rows, no
  introspection endpoint, nothing in the response headers or metrics), so the
  chip never attributes activity to a session — it would be guessing. See the
  roadmap for what would make per-session causes possible again.
- **Cross-machine desktop.** The desktop app polls the gateway it is connected
  to; verify the chip appears when the app connects to a remote gateway. If it
  does not, check that the plugin is enabled on the gateway side and that the
  desktop half was reloaded.
- Basalt releases roughly weekly with breaking flag changes; this plugin reads
  only stable status endpoints (`/status`, `/v1/status`, `/slots`).

## Roadmap

1. Per-session causes — only if Basalt ever exposes the owning session on
   `/slots` rows; attribution would then be a direct read, not an inference.
2. Surface the same readout in the TUI.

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