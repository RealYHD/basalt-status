# Changelog

All notable changes to this project are documented in this file.

The format is based on [Keep a Changelog](https://keepachangelog.com/en/1.1.0/),
and this project adheres to [Semantic Versioning](https://semver.org/spec/v2.0.0.html).

## [Unreleased]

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

[Unreleased]: https://github.com/RealYHD/basalt-status/compare/v0.1.0...HEAD
[0.1.0]: https://github.com/RealYHD/basalt-status/releases/tag/v0.1.0