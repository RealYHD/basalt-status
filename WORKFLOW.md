# Workflow

This repository follows the [git flow](https://nvie.com/posts/a-successful-git-branching-model/)
branching model with semantic versioning and semantic releases — the releases
themselves are automated by [semantic-release](https://github.com/semantic-release/semantic-release)
in CI.

## Branches

| Branch | Purpose | Lifetime |
|--------|---------|----------|
| `master` | Stable, released code only. Merging here triggers an automated release. | Permanent |
| `develop` | Integration branch. Feature work lands here first. | Permanent |
| `feature/*` | Individual features, branched from `develop`. | Deleted after merge |
| `hotfix/*` | Emergency fixes branched from `master`, merged to both `master` and `develop`. | Deleted after merge |

## Rules

1. Never commit directly to `master` or `develop` — the one exception is
   release chores (changelog curation, see below), which CI ignores for
   versioning purposes.
2. `feature/*` branches are cut from `develop` and merged back into `develop`
   with `--no-ff` so the feature history stays visible.
3. A release happens automatically when `develop` (or a hotfix) is merged
   into `master`: CI's `release` job computes the version, syncs the version
   files, tags `vX.Y.Z`, and publishes the GitHub release. There is no
   `release/*` branch, no manual version bump, and no manual tag any more.
4. After every release, back-merge `master` into `develop` promptly — this
   carries the version-sync commit (`plugin.yaml` + `manifest.json`) so the
   two branches stay aligned.
5. `master` always carries the latest stable tag.

## Commits

- Conventional commit prefixes decide the release impact:
  - `feat:` — minor version (0.x: `0.4.4` → `0.5.0`)
  - `fix:`, `perf:` — patch version
  - `BREAKING CHANGE` footer or `!` after the type — major version
  - `docs:`, `chore:`, `ci:`, `test:`, `style:`, `refactor:` — no release
    (they ship with the next feat/fix)
- Commit bodies carry the "why" — they feed the auto-generated GitHub
  release notes.
- Author is Harrison Deng; every commit carries the trailer
  `Co-Authored-By: Murphy Gargantua <murphygargantua@agentmail.to>`.
- Commit messages describe the change, not the session. Never rewrite or
  drop existing commit messages.

## Versioning and releases

- Semantic Versioning 2.0.0: `MAJOR.MINOR.PATCH`, computed by
  semantic-release from the commits since the last tag (`.releaserc.json`).
  - `MAJOR` — incompatible changes to the plugin API, config keys, or
    desktop/backend contract.
  - `MINOR` — backward-compatible functionality (new endpoints, new config
    keys).
  - `PATCH` — backward-compatible fixes.
- The resolved version is synced automatically into `plugin.yaml` and
  `dashboard/manifest.json` by `scripts/sync-version.py` (via
  `@semantic-release/exec`); CI's manifest check guards that the two agree.
- Every release is a git tag `vX.Y.Z` on `master` plus a GitHub Release
  whose notes are auto-generated from the commits.
- `CHANGELOG.md` stays hand-curated (Keep a Changelog). After a release,
  move the `[Unreleased]` entries into a dated `[X.Y.Z]` section and add
  the compare links; commit it as `docs:` directly on `master` (the
  documented exception to rule 1 — a `docs:` commit never cuts a release),
  then back-merge. The `[Unreleased]` section accumulates on `develop`.

## Release flow (automated)

1. Land feature work on `develop` (CI runs the tests).
2. Merge `develop` into `master`.
3. CI: the `test` job runs, then the `release` job — semantic-release
   computes the version, syncs the version files, commits them as
   `chore(release): vX.Y.Z [skip ci]`, tags `vX.Y.Z`, and publishes the
   GitHub release. If nothing releasable landed, it exits without
   releasing (docs-only merges are normal here).
4. Back-merge `master` into `develop`.
5. Curate `CHANGELOG.md` as a `docs:` commit on `master`; back-merge.
6. Deploy locally (manual): tar the released tree into
   `~/.hermes/plugins/basalt-status/` (excluding `.git`, `tests`,
   `node_modules`), then `hermes plugins disable basalt-status &&
   hermes plugins enable basalt-status`, and parity-check the changed
   files.

## Future pre-release channels (not configured)

semantic-release can publish `X.Y.Z-alpha.N` / `X.Y.Z-beta.N` pre-releases
from dedicated branches. To enable: add e.g. `{"name": "alpha",
"prerelease": true}` to the `branches` array in `.releaserc.json` and
create the branch. Nothing happens until both are done.
