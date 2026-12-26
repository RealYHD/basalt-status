<p align="center">
  <img src="assets/banner.png" alt="Basalt Status — a persistent statusbar monitor for the local Basalt inference engine" width="100%">
</p>

<h1 align="center">Basalt Status</h1>

<p align="center">
  <a href="https://github.com/RealYHD/hermes-basalt-status/actions/workflows/ci.yml"><img src="https://github.com/RealYHD/hermes-basalt-status/actions/workflows/ci.yml/badge.svg" alt="CI"></a>
  <a href="LICENSE"><img src="https://img.shields.io/badge/license-MIT-blue" alt="License: MIT"></a>
  <img src="https://img.shields.io/badge/hermes-%E2%89%A50.23.6-lightgrey" alt="Hermes >= 0.23.6">
</p>

A Hermes desktop plugin that keeps a **persistent** statusbar monitor of your
local [Basalt](https://basaltllm.com) inference engine: it shows the **live
state of every slot** — `idle · ↑ 42% · ↓ 79 tok/s`, plus `· 1 queued` when
requests wait — with the model and per-slot detail in the tooltip. The chip
shows prefill progress only (`↑ 42%`); decoding rates are the engine's own
`tok_s` and prefill rates (hover tooltip only) are derived from
`prefill_done` over the request's `started` (the engine publishes no live
prefill rate — see Caveats).

The monitor is honest by design: Basalt does not publish which session owns
which slot, so the chip never claims one. It reports exactly what the engine
publishes about each slot, and nothing more. (Earlier versions tried to name
*why* your call was waiting with cause messages; v0.4.0 removed that —
attribution had to be inferred, and inference was wrong enough to matter.)

The display half is observation only. The plugin's one request-side effect is
the session-affinity header described below (opt out via `inject_session_id`),
and every code path fails open: with the plugin disabled, the agent behaves
exactly as before.

## What the chip shows

| Engine condition | Chip |
|------------------|------|
| Every slot idle | `idle · idle · idle` |
| A slot is working | `idle · ↑ 42% · idle`, `idle · ↓ 79 tok/s · idle`, … |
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
   GET /api/plugins/basalt-status/state               "idle · ↑ 42% · ↓ 79 tok/s · 1 queued"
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

The repository root **is** the plugin directory. The repository slug is
`hermes-basalt-status`; the plugin ID stays `basalt-status` — the install
directory, REST namespace and config key all derive from the ID, never the
repository name.

### Gateway side (where Hermes runs)

```sh
hermes plugins install RealYHD/hermes-basalt-status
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
  nothing extra — `hermes plugins install` auto-adopts the desktop half into
  `<hermes home>/desktop-plugins/basalt-status/`.
- **Split machine** (e.g. desktop app on Windows, gateway on a server): copy
  `desktop/plugin.js` to the desktop app's Hermes home:
  `<hermes home>/desktop-plugins/basalt-status/plugin.js` (the folder name must
  match the plugin id). The app watches that folder and hot-loads the file;
  "Reload desktop plugins" from the app's ⌘K menu is the fallback if it does
  not appear. `hermes doctor` prints the active home if unsure.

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
| `inject_session_id` | boolean | `true` | Stamp `x-session-id` on provably-Basalt calls (session affinity; requires server-side prompt caching — [details](#what-inject_session_id-actually-does)) |

The poll interval (1000 ms) is a constant in `desktop/plugin.js`.

## What `inject_session_id` actually does

`inject_session_id` stamps Basalt's native `x-session-id` header on
provably-Basalt calls. Basalt reads that header and pins the conversation to
one slot — its documented affinity behaviour — so the conversation's K/V
stays resident on that slot instead of being shared out among unowned
traffic.

What that buys you, honestly:

- **The pinning is what the plugin contributes.** A conversation keeps
  returning to the slot that already holds its K/V, so the next turn
  continues in place — the engine skips moving or restoring cached state
  (park/unpark between the RAM and disk tiers, checkpoint loads, or a cold
  re-prefill) to serve it. Routing, independent of any cache.
- **The latency win on warm continuations mostly isn't the header's.** It
  comes from Basalt's *prompt cache*, which is content-keyed: an identical
  conversation prefix is reused whether or not a session id is attached. The
  header's job is keeping each conversation's slot resident, so that reuse
  survives when several conversations run at once.
- **Requirement: the server's prompt-cache pool must be on.** Basalt keeps
  conversation checkpoints in a pool sized by `prompt-cache` (default `6`;
  `--prompt-cache 0` switches the pool off). The warm-continuation speedup is
  cache-driven; with the pool off there is nothing to reuse, and the header
  alone will not make second turns fast.
- **Concurrency is where pinning earns its keep.** With several
  conversations at once (sessions, cron, subagents), each keeps its K/V on
  its own slot instead of evicting one another — that is the regime where
  pinning keeps cold prefills from creeping back under load.
- **First turns never benefit** — there is nothing to reuse yet.
- **One slot? Pinning has nothing to pick.** Basalt conditions its
  session→slot routing on having several slots to choose between, and its
  cache identification is content-keyed regardless: the engine tokenizes
  every prompt and matches it against what each slot holds, its checkpoints
  and the parked conversations. A single-slot engine therefore still reuses
  cache without the header — the header is inert but harmless there, and
  starts earning its keep at `--max-running 2+`.

Scope notes: the middleware covers the main turn dispatch only; auxiliary
calls (compression, titles, vision) bypass it. Hermes also ships a native
opt-in (`providers.<name>.session_affinity_header` on a provider entry) that
covers auxiliary calls too and keys on a conversation-root value stable
across compaction; typical Basalt provider entries do not declare it, so this
plugin's middleware is what stamps the header. The two coexist safely — the
plugin never overrides an existing session header.

So: keep it enabled for multi-conversation workloads; do not expect it to be
the reason a single conversation's second turn is fast. That is the server's
prompt cache doing its job.

## Endpoints

| Route | Returns |
|-------|---------|
| `GET /api/plugins/basalt-status/state` | `{base_url, detail}` — `detail.slots` is the per-slot readout (id, state, busy, tok/s, derived prefill tok/s, generated/max tokens, prompt/prefill tokens, ctx_used/n_ctx, reused); plus `queued`, `slots_total` / `slots_busy` / `slots_ready`, `waking`, `model`, `errors` |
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

## Basalt forks (other GPU generations)

Basalt targets NVIDIA Blackwell (`sm_120`); community ports bring it to older
generations — e.g. **Sandstone / [Basalt-Turing]** (Turing `sm_75`, based on
Basalt 0.11.0, tested on a Quadro RTX 8000) and **[Basalt-RTX40]** (Ada
Lovelace `sm_89`, RTX 40-series plus L4/L40/RTX 6000 Ada). **basalt-status
should work against any of them unchanged**, because the monitor is a pure
HTTP status consumer: it never touches CUDA, drivers, or GPU identity, and a
GPU generation changes Basalt's kernel layer — not its HTTP contract. Both
forks above adapt the architecture/kernel layer, keep Basalt's serving stack
and docs tree, and advertise the same OpenAI/Anthropic-compatible APIs.

What actually matters is the status-endpoint contract. The monitor reads:

| Endpoint | Fields the monitor uses | If a fork changes them |
|----------|-------------------------|------------------------|
| `GET /status` | `queued`, `model` (fallback) | queue tail disappears; counts read 0 |
| `GET /v1/status` | `concurrency.{serving, running, queued, preempted, requested}`, `loading`, `asleep`, `auto_load`, `model` | engine-wide numbers read 0/false; the per-slot rows still carry the display |
| `GET /slots` | rows: `id`, `is_processing`, `state`, `tok_s`, `generated`, `max_tokens`, `prompt_tokens`, `prefill_done`, `ctx_used`, `n_ctx`, `reused`, `started` | a missing `state` falls back to busy/idle from `is_processing`; a missing / null number stays `null` (chip: bare arrow, tooltip: segment omitted) — distinct from an explicit `0`, which shows as `0 tok/s` / `0%`. No live prefill rate is published (`tok_s` is `0.0` and `prompt_ms` is `null` while prefilling), so `prefill_tok_s` is derived as `prefill_done / (now − started)` |
| header `x-session-id` | understood by Basalt (documented session affinity → warm K/V) | a fork that doesn't know the header ignores it — harmless, no affinity |

Degradation is layered and fail-open: full per-slot display → partial display
(zeros where a field is missing) → `basalt unreachable` when the engine can't
be read at all. The agent is never affected.

To monitor a fork, point the plugin's `base_url` setting at that engine — the
affinity middleware follows the same setting, so `x-session-id` injection
works there too. One plugin instance monitors one engine. A 30-second proof
against a running fork:

```sh
curl -s http://<fork-host>:11434/status | head -c 200
curl -s http://<fork-host>:11434/slots  | head -c 200
```

If both answer in Basalt shape, the chip works verbatim.

*Compatibility for the forks above is based on their published READMEs and
docs trees (checked 2026-12-24), not on their live status implementations — a
fork that redefines the status API would degrade per the table above rather
than break.*

[turing]: https://github.com/Wixely/Basalt-Turing
[rtx40]: https://github.com/FahadAlAlawi/Basalt-RTX40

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