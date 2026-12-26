# Changelog

All notable changes to this project are documented in this file.

The format is based on [Keep a Changelog](https://keepachangelog.com/en/1.1.0/),
and this project adheres to [Semantic Versioning](https://semver.org/spec/v2.0.0.html).

## [Unreleased]

## [0.6.0] - 2026-12-26

### Changed

- **Missing numbers are no longer shown as 0.** Per-slot fields the
  server does not supply (`tok_s`, `prefill_done`, `prompt_tokens`, …)
  now stay `null` end-to-end instead of defaulting to 0: the chip shows
  a bare `↑` / `↓` and the tooltip omits the segment. An explicit `0`
  from the server is still a measurement and shows as `↓ 0 tok/s` /
  `↑ 0%` / `ctx 0%`.

## [0.5.0] - 2026-12-26

### Added

- README header: generated banner (`assets/banner.png`, regenerable source in
  `assets/banner.html`), centered title, and a badge row (CI status, MIT
  license, minimum Hermes version).

### Changed

- **Chip shows live rates, not state words.** Decoding slots show their
  `tok_s` behind a down-arrow (`↓ 79 tok/s`, or a bare `↓` before the first
  token); prefilling slots show a derived prefill rate
  behind an up-arrow (`↑ 2.5k tok/s`, or a bare `↑` before the first
  2048-token chunk lands). Basalt publishes no live prefill rate on
  `/slots` (`tok_s` stays `0.0`, `prompt_ms`/`ttft_s`/`reused` stay
  `null` until decoding starts), so `prefill_tok_s` is derived as
  `prefill_done / (now − started)` — verified live at 2,695–2,860 tok/s
  against the server's final `prompt_per_second` of 3,004. Idle slots
  still read `idle`; the tooltip carries the full state word.
- **Prefill progress percentage.** Prefilling slots show `↑ 42%` on the
  chip (bare `↑` before the first chunk); the prefill rate itself
  (`↑ 2.5k tok/s`) stays in the hover tooltip alongside
  `prefill 16.4k/37.7k (44%)`. It is exact, not estimated: `/slots`
  already publishes both `prefill_done`
  and the total `prompt_tokens`, so the percentage is their ratio —
  no Hermes SDK body counting needed (the `llm_request` middleware sees
  raw `api_kwargs`, but only as un-tokenized text, and the chip is
  deliberately session-blind). Clamped to 100; cached prompts snap
  straight there.
- **Repository renamed to `hermes-basalt-status`** (GitHub redirects the old
  URL, so existing clone URLs and release links keep working). The plugin ID,
  display label, install directory, REST namespace and config key are
  unchanged — none of them were ever derived from the repository name. The
  README install line and the GitHub description now reference the new slug.
- **README accuracy pass**: the intro now acknowledges the session-affinity
  half instead of calling the whole plugin observation-only; the desktop
  install notes cover hot-loading and `hermes plugins install` auto-adoption;
  the prompt-cache requirement cites the real `prompt-cache` pool setting
  (default `6`, `--prompt-cache 0` off) rather than an on/off flag; the forks
  table no longer claims an unverified minimum Basalt version for
  `x-session-id`.

## [0.4.3] - 2026-12-24

### Added

- README: the `inject_session_id` section now explains what pinning avoids
  — moving or restoring cached state (park/unpark churn, checkpoint loads,
  cold re-prefill) by continuing the conversation on the slot that already
  holds its K/V — and how a single-slot engine behaves (pinning inert;
  cache identification is content-keyed, so reuse still happens without
  the header).

## [0.4.2] - 2026-12-24

### Added

- README: **What `inject_session_id` actually does** — how the `x-session-id`
  header pins a conversation to its slot, why the warm-continuation speedup
  is mostly Basalt's content-keyed prompt cache rather than the header, the
  server-side requirement (prompt caching enabled), and scope notes
  (main-turn-only coverage; Hermes's native opt-in alternative). Config-table
  pointer added.

## [0.4.1] - 2026-12-24

### Added

- README: **Basalt forks (other GPU generations)** section — why GPU-generation
  forks (Turing via Sandstone/Basalt-Turing, Ada via Basalt-RTX40) should work
  unchanged: the monitor is a pure HTTP status consumer and never touches GPU
  identity; the exact endpoint/field contract a fork must retain; the layered
  fail-open degradation; how to point `base_url` at a fork; and a 30-second
  curl proof. Compatibility claims are sourced from the forks' published
  READMEs/docs trees, not their live implementations.

## [0.4.0] - 2026-12-24

### Changed

- **The chip is now a per-slot engine monitor.** It always shows the live
  state of every Basalt slot (`idle · prefilling · idle`, plus `· 1 queued`
  when requests wait), with per-slot detail in the tooltip (state, tok/s,
  generated / max tokens or prefill progress, context usage) plus queue depth
  and model. `waking model` and `basalt unreachable` remain as engine-state
  fallbacks.
- New `GET /state` route. `GET /wait-state` becomes a deprecated alias
  (same payload) so chip builds before v0.4.0 degrade to the plain readiness
  line instead of vanishing.

### Removed

- **Per-session attribution and wait-cause messages.** Basalt does not
  expose the session↔slot binding (no owner field on `/slots` rows, no
  introspection endpoint, nothing in response headers or metrics), so
  attribution had to be inferred — and inference was wrong enough to matter
  (the "reading transcript while I wasn't waiting" class). Gone: cause
  classification, the learned session→slot map (`slotmap.json`), the
  in-flight stamp hooks and registry, the 2 s show-after threshold, and the
  `in_flight` / `cause` / `elapsed_ms` / `attributed` / `slot` response
  fields.
- The agent-side hooks (`pre_api_request`, `post_api_request`,
  `api_request_error`) are no longer registered. The plugin's only
  agent-side behavior is now the `llm_request` session-affinity middleware,
  kept for warm K/V — request routing, not display.

## [0.3.0] - 2026-12-24

### Added

- **Per-session attribution** (fixes engine-wide cause leakage): the new
  `llm_request` middleware stamps Basalt's native `x-session-id` header on
  provably-Basalt calls, giving each conversation its own slot (warm K/V,
  affinity). The backend learns a sticky session→slot map (`slotmap.json`,
  cleared on engine restart) and reads causes from the asking session's own
  slot row — decoding means tokens are flowing (no cause, whatever other
  slots do), prefill decides `reading` vs `restoring` from per-slot signals
  only. Engine-wide `file_reads`/queue signals no longer leak into an
  attributed cause.
- New config key `inject_session_id` (default `true`) to disable injection.
- New `wait-state` response fields `attributed` and `slot`.

### Changed

- Backend docstring cause table now matches the v0.2.3 chip wording.

## [0.2.3] - 2026-12-24

### Changed

- Wait-cause wording shortened to a verb-phrase family:
  `provider is currently busy` → `waiting for slot`,
  `provider is reading transcript` → `reading transcript`
  (`restoring conversation` and `waking model` unchanged).

## [0.2.2] - 2026-12-23

### Changed

- An in-flight call stamp with an empty or missing `base_url` is no longer
  assumed to be a Basalt call: a cause message now requires a proven
  base-URL match against the configured engine (cloud-provider safety).

## [0.2.1] - 2026-12-23

### Changed

- Chip wording: `3/3 slots ready` → `3/3 local slots ready` (the queued tail
  follows: `2/3 local slots ready · 1 queued`).

## [0.2.0] - 2026-12-23

### Changed

- The statusbar chip is now **persistent**: it always shows Basalt slot
  readiness (`2/3 slots ready · 1 queued`) instead of appearing only during
  waits, so it no longer pops in and out abruptly.
- The wait-cause message joins the slot line while the asked session's call
  is actually waiting past the 2 s threshold
  (`provider is currently busy · 4s · 2/3 slots ready`).
- `GET /wait-state` always answers with engine status; `detail` gains
  `slots_total`, `slots_busy` and `slots_ready` (from `/slots` processing
  rows, falling back to `/v1/status.concurrency`). `in_flight` and
  `elapsed_ms` gate the cause message.

### Added

- `basalt unreachable` chip state when the engine cannot be read.
- README: Settings → Plugins toggle note — the desktop half has a per-device
  enable toggle separate from the gateway's `plugins.enabled`.

## [0.1.0] - 2026-12-23

### Added

- Backend plugin for Hermes: three per-call API hooks (`pre_api_request`,
  `post_api_request`, `api_request_error`) stamp a filesystem registry of
  in-flight provider calls, keyed by session.
- Dashboard backend (`dashboard/plugin_api.py`) mounted at
  `/api/plugins/basalt-status/`: `GET /wait-state?session_id=…` answers
  whether a session's call is in flight and classifies what the local
  Basalt engine is doing about it; `GET /engine` exposes the raw snapshot
  for debugging.
- Cause classification from Basalt's `/status`, `/v1/status` and `/slots`:
  slot contention (`queued`), conversation-cache restore (`restoring`),
  cold prompt read (`reading`), and model wake (`waking`, optional).
- Desktop half (`desktop/plugin.js`): a statusbar chip that polls the
  backend while the focused turn is busy and names the cause of the wait
  once it passes the 2 s show-after threshold, with a detail tooltip.
- Configuration: `base_url`, `show_waking`, `cache_ttl_ms` under
  `plugins.entries.basalt-status.settings`.
- Unit tests for the classifier, base-URL normalization, the in-flight
  registry, and the wait-state endpoint (stdlib `unittest`, no network).

### Notes

- Observation only: every path fails open; with the plugin disabled the
  agent behaves exactly as before.
- Queue numbers are server-wide (documented heuristic); per-request
  attribution is planned for a later release.

[Unreleased]: https://github.com/RealYHD/hermes-basalt-status/compare/v0.6.0...HEAD
[0.6.0]: https://github.com/RealYHD/hermes-basalt-status/releases/tag/v0.6.0
[0.5.0]: https://github.com/RealYHD/hermes-basalt-status/releases/tag/v0.5.0
[0.4.3]: https://github.com/RealYHD/basalt-status/releases/tag/v0.4.3
[0.4.2]: https://github.com/RealYHD/basalt-status/releases/tag/v0.4.2
[0.4.1]: https://github.com/RealYHD/basalt-status/releases/tag/v0.4.1
[0.4.0]: https://github.com/RealYHD/basalt-status/releases/tag/v0.4.0
[0.3.0]: https://github.com/RealYHD/basalt-status/releases/tag/v0.3.0
[0.2.3]: https://github.com/RealYHD/basalt-status/releases/tag/v0.2.3
[0.2.2]: https://github.com/RealYHD/basalt-status/releases/tag/v0.2.2
[0.2.1]: https://github.com/RealYHD/basalt-status/releases/tag/v0.2.1
[0.2.0]: https://github.com/RealYHD/basalt-status/releases/tag/v0.2.0
[0.1.0]: https://github.com/RealYHD/basalt-status/releases/tag/v0.1.0