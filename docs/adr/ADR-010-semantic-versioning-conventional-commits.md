# ADR-010: Version numbers from Conventional Commits

- **Status:** Accepted
- **Date:** 23.11.2026
- **Implementation (28.11.2026):** Done. `scripts/next_version.py` and `release.yaml`, tests in `tests/test_pipeline_scripts.py`. First release: v0.1.0.

## Context

Every deploy should have a clear version, so we know which code runs in the cluster, can roll back to a known version, and see the version in `/health`. Choosing the number by hand is easy to forget and inconsistent between three people.

## Options

1. **Version by hand** (edit a file before each release). Simple, but often forgotten.
2. **Commit hash as version.** Unique, but says nothing about the kind of change.
3. **`python-semantic-release`.** Computes the version from the commits, but it commits a changelog and version files back to `main`, which branch protection blocks.
4. **Our own small script** (`scripts/next_version.py`) that computes the version from Conventional Commits and only creates a git tag.

## Decision

We use option 4.

| Commit type since the last tag | New version (from 1.2.3) |
|---|---|
| `feat!:` or `BREAKING CHANGE:` in the body | 2.0.0 |
| `feat:` | 1.3.0 |
| `fix:` or `perf:` | 1.2.4 |
| only `docs`, `ci`, `chore`, `test`, ... | no release, no deploy |

The first release starts from 0.0.0. Pull requests are merged only with "Squash and merge", so each PR becomes **one** commit on `main` whose message is the PR title. Only the PR title must follow the format; commits inside the PR can be named freely ("wip", "fix typo").

A small workflow (`pr-title.yaml`, `scripts/check_commits.py`) checks the title. It re-runs when the title is edited on GitHub, without re-running the test suite. The release job creates the tag `vX.Y.Z` and a GitHub Release with generated notes. CD builds the images as `fairtag-<service>:X.Y.Z`.

## Trade-offs

**Advantages**
- The version follows from the work done, no manual step.
- Nothing is committed to `main`, so it works with branch protection.
- About 100 lines of Python with unit tests: every line can be explained.
- Image tags are unique per version, so Kubernetes never runs a stale `:latest` image.

**Disadvantages**
- Every PR title must use the agreed format (enforced by the "PR title" check); a wrong title is fixed on GitHub, no git commands needed.
- Works only with squash merges: a normal merge would bring the unchecked branch commits to `main`.
- No automatically maintained CHANGELOG file; the GitHub Release notes replace it.

**Sustainability**

Changes that don't touch the running system (documentation, CI config) produce no release, so no images are built and nothing is redeployed.

## Consequences

- Team rule for PR titles: `type(optional scope): description`, types `feat`, `fix`, `perf`, `docs`, `style`, `refactor`, `test`, `build`, `ci`, `chore`, `revert`.
- Repository setting: Settings → General → Pull Requests → allow only "squash merging", with the default commit message "Pull request title".
- Branch protection requires the checks "CI passed" and "PR title".
