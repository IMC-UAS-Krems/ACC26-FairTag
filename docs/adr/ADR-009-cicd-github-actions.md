# ADR-009: CI/CD pipeline: GitHub Actions on a self-hosted runner, versions from PR titles, merge gate

- **Status:** Accepted
- **Date:** 23.11.2026 (ADR-010 and ADR-011 merged into this ADR on 29.11.2026)
- **Implementation (29.11.2026):** Workflows `ci`, `pr-title`, `release` and `cd` in `.github/workflows/`; `scripts/next_version.py` and `scripts/check_commits.py` with tests in `tests/test_pipeline_scripts.py`; `fail_under = 90` in `pyproject.toml`. All releases were created from PR titles. Branch protection on `main` is on: a pull request needs at least 1 approval from a teammate, a code owner review, and the status checks "CI passed" and "PR title", and only squash merges are allowed. CodeCarbon measures every CI test run; the result is in the job's artifact and on the Grafana system-health dashboard (ADR-013).

## Context

The course requires a CI/CD pipeline for testing, building and deployment. The code is on GitHub. The cluster runs in minikube on a laptop, which GitHub's own machines cannot reach. In the course example (`9-cicd`) every workflow runs on a **self-hosted runner**, so tests, AI inference and deployment happen on our own machine, with local data and local models.

Three people commit code, and every merge to `main` is released and deployed automatically. So we need three things: a place to run the pipeline, a clear version for each deploy (to know what runs in the cluster, roll back to it and show it on `/health`), and a gate that stops untested code before it reaches `main`. N1 (same input, same score) also needs tests to be guaranteed.

## Options

**Where the pipeline runs**
1. **GitLab CI.** Strong all-in-one tooling, but our repository is on GitHub.
2. **Everything on GitHub-hosted runners.** No setup, but they cannot reach the local minikube cluster, and code and data leave our machine.
3. **CI on GitHub-hosted runners, CD on a self-hosted runner.** Pull requests are checked even when the laptop is off, but the checks don't run locally as in the course.
4. **Everything on a self-hosted runner** (as in `9-cicd`), with GitHub-hosted runners only as a fallback.

**How a version number is chosen**
1. **By hand** (edit a file before each release). Simple, but often forgotten and inconsistent between three people.
2. **Commit hash.** Unique, but says nothing about the kind of change.
3. **`python-semantic-release`.** Computes the version from the commits, but commits a changelog and version files back to `main`, which branch protection blocks.
4. **Our own small script** (`scripts/next_version.py`) that computes the version from the Conventional Commits title and only creates a git tag.

**What may be merged into `main`**
1. **No rule, just "please write tests".** Easy, but coverage drops under time pressure.
2. **Measure coverage but don't block.** Visible, but not enforced.
3. **Block the merge if total coverage is below 90 %**, enforced by branch protection.

## Decision

**1. Runner: option 4.** Four workflows:

| Workflow | Trigger | Runner | What it does |
|---|---|---|---|
| `ci.yaml` | every pull request to `main` | self-hosted* | lint, all tests with coverage ≥ 90 %, Helm lint + schema check (single node and zones), alert-rule check, Docker builds |
| `pr-title.yaml` | pull request opened, edited or updated | self-hosted* | PR title follows Conventional Commits; a few seconds, re-runs on title edits without re-running the tests |
| `release.yaml` | push to `main` | self-hosted* | computes the version, creates tag + GitHub Release (REST API with curl), then calls CD |
| `cd.yaml` | after a release, manual, or hourly | self-hosted | carbon gate (ADR-012), build images with the version tag, `helm upgrade --atomic --reset-then-reuse-values`, smoke test, rollback |

\* The runner comes from the repository variable `RUNNER` (default `self-hosted`). If the runner laptop is off, `RUNNER=ubuntu-latest` moves CI, PR title and release to GitHub's machines without a code change. CD always needs the self-hosted runner, because it deploys to the local cluster. Each job creates its own Python virtual environment and deletes it at the end (as in `9-cicd`). Services in the cluster are reached through `kubectl proxy` (`scripts/with_proxy.sh`), because on macOS the minikube IP and NodePorts can't be reached from the host. `scripts/ci_local.sh` runs the same checks without GitHub.

**2. Versions: option 4.** Pull requests are merged only with "Squash and merge", so each PR becomes **one** commit on `main` whose message is the PR title. Only the title must follow the format; commits inside the PR can be named freely. The first release starts from 0.0.0.

| PR title type since the last tag | New version (from 1.2.3) |
|---|---|
| `feat!:` or `BREAKING CHANGE:` in the body | 2.0.0 |
| `feat:` | 1.3.0 |
| `fix:` or `perf:` | 1.2.4 |
| only `docs`, `ci`, `chore`, `test`, ... | no release, no deploy |

The release job creates the tag `vX.Y.Z` and a GitHub Release with generated notes; CD builds the images as `fairtag-<service>:X.Y.Z`.

**3. Merge gate: option 3.** CI runs `pytest --cov` over all services and the pipeline scripts with `fail_under = 90`. Branch protection on `main` requires a pull request with 1 approval from a teammate, a code owner review and the status checks "CI passed" and "PR title"; direct pushes are not possible. Tests that need the running cluster and models (`tests/ai_eval`) are not part of CI; they run in CD on a GREEN grid (ADR-012). The coverage report is attached to every CI run.

## Trade-offs

**Advantages**
- Same setup as the course: tests, inference and deployment run on our own machine; code, data and models stay local.
- Only released versions are deployed, with the exact tagged code. Image tags are unique per version, so Kubernetes never runs a stale `:latest` image.
- The version follows from the work done; nothing is committed back to `main`, so it works with branch protection. The script is about 100 lines with unit tests.
- Every change on `main` is tested and reviewed by a second person; one threshold for the whole team, checked by a machine.
- Failed deploys are rolled back automatically: `helm --atomic` if pods do not get ready, `helm rollback` if the smoke test fails.

**Disadvantages**
- The runner must be installed and running; while it is off, pull requests wait (or we switch `RUNNER`). One runner runs jobs one after another.
- The runner machine needs Python 3, Docker, Helm, kubectl, minikube and curl in its PATH. On a Mac without admin rights CodeCarbon only estimates CI energy.
- Every PR title must use the agreed format (a wrong title is fixed on GitHub). Only squash merges work: a normal merge would bring the unchecked branch commits to `main`. No CHANGELOG file; the Release notes replace it.
- Coverage counts executed lines, not whether the tests check the right thing. Code that talks to Kubernetes or Ollama needs fakes to be covered, and 90 % can slow us down close to the deadline.

**Sustainability**
- No cloud machine is started for each check; the laptop that is already running does the work. Docker's layer cache and pip's cache are kept between runs.
- A new push to the same pull request cancels the outdated CI run.
- Documentation-only and CI-only changes create no release, so no images are built and nothing is redeployed.
- A bug found in CI costs one short test run; after a deploy it costs a rebuild, a redeploy and maybe a rollback. The test run itself is measured with CodeCarbon: about 27 s, 0.22 Wh and 0.024 g CO₂e for all 641 tests on the demo laptop (03.12.2026; CodeCarbon's estimate from the CPU's TDP, Austrian grid).
- Unused (dangling) images in minikube are removed after each deploy. The previous version's images stay, so `helm rollback` can start them again without a rebuild.

## Consequences

- PR titles: `type(optional scope): description`, types `feat`, `fix`, `perf`, `docs`, `style`, `refactor`, `test`, `build`, `ci`, `chore`, `revert`.
- Each person writes tests for their own code in `tests/`.
- Repository settings: branch protection on `main` (1 approval, code owner review, required checks "CI passed" and "PR title", branches need not be up to date), only squash merging with the PR title as default message, secret `POSTGRES_PASSWORD`, workflow permissions "read and write", optional variable `RUNNER`.
- CD keeps the values the cluster was installed with (`--reset-then-reuse-values`, Helm ≥ 3.14): a deploy changes the image version, not the setup (zone mode, check interval, local values file).
- Runner setup as in `9-cicd` (`./config.sh`, then `./svc.sh install`). On the Mac, add `~/.docker/bin` and `~/.local/bin` to `actions-runner/.path`.
