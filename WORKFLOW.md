# Workflow

This repository follows the [git flow](https://nvie.com/posts/a-successful-git-branching-model/)
branching model with semantic versioning and semantic releases.

## Branches

| Branch | Purpose | Lifetime |
|--------|---------|----------|
| `master` | Stable, released code only. Every merge here is tagged. | Permanent |
| `develop` | Integration branch. Feature work lands here first. | Permanent |
| `feature/*` | Individual features, branched from `develop`. | Deleted after merge |
| `release/*` | Release preparation (version bumps, changelog finalization). | Deleted after merge to `master` and `develop` |
| `hotfix/*` | Emergency fixes branched from `master`, merged to both `master` and `develop`. | Deleted after merge |

## Rules

1. Never commit directly to `master` or `develop`. All changes arrive via
   pull request or a reviewed merge from `feature/*` or `hotfix/*`.
2. `feature/*` branches are cut from `develop` and merged back into `develop`
   with `--no-ff` so the feature history stays visible.
3. A release is a `release/vX.Y.Z` branch cut from `develop`. When it is
   ready, it merges into `master` (and gets the `vX.Y.Z` tag) and into
   `develop`.
4. `master` always carries the latest stable tag. `develop` always carries
   the next version in preparation.

## Commits

- Conventional commit prefixes: `feat:`, `fix:`, `test:`, `docs:`, `refactor:`,
  `chore:`, `ci:`.
- Author is Harrison Deng; every commit carries the trailer
  `Co-Authored-By: Murphy Gargantua <murphygargantua@agentmail.to>`.
- Commit messages describe the change, not the session. Never rewrite or
  drop existing commit messages.

## Versioning and releases

- Semantic Versioning 2.0.0: `MAJOR.MINOR.PATCH`.
  - `MAJOR` — incompatible changes to the plugin API, config keys, or
    desktop/backend contract.
  - `MINOR` — backward-compatible functionality (new causes, new endpoints,
    new config keys).
  - `PATCH` — backward-compatible fixes.
- Every release is a git tag `vX.Y.Z` on `master` plus a GitHub Release whose
  notes are taken from `CHANGELOG.md`.
- `CHANGELOG.md` follows Keep a Changelog; the `[Unreleased]` section
  accumulates changes on `develop` and is finalized on the release branch.

## Release checklist

1. Cut `release/vX.Y.Z` from `develop`.
2. Move the `[Unreleased]` entries into a dated `[X.Y.Z]` section.
3. Bump `version` in `plugin.yaml` and `dashboard/manifest.json` together.
4. Run the test suite (`python -m unittest discover -s tests -v`).
5. Merge into `master`, tag `vX.Y.Z`, merge into `develop`, delete the
   release branch.
6. Push `master`, `develop`, and the tag; create the GitHub Release.