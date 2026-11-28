# ADR-009: CI/CD with GitHub Actions on a self-hosted runner

- **Status:** Accepted
- **Date:** 23.11.2026
- **Implementation (28.11.2026):** Done. Workflows `ci`, `pr-title`, `release` and `cd` in `.github/workflows/`; the release created v0.1.0. Still open: a permanent self-hosted runner on the demo laptop (without it, release and deploy wait in the queue).

## Context

The course requires a CI/CD pipeline for testing, building and deployment. The code is on GitHub. The cluster runs in minikube on a laptop, which GitHub's own machines cannot reach. In the course example (`9-cicd`) every workflow runs on a **self-hosted runner**, so tests, AI inference and deployment happen on our own machine: in a controlled local environment, with local data and local models. Three people commit code, so broken changes must be stopped before they reach `main`.

## Options

1. **GitLab CI.** Strong all-in-one tooling, but our repository is on GitHub.
2. **Everything on GitHub-hosted runners.** No setup, but they cannot reach the local minikube cluster, and code and data leave our machine.
3. **CI on GitHub-hosted runners, CD on a self-hosted runner.** Pull requests are checked even when the laptop is off, but the checks don't run locally as in the course.
4. **Everything on a self-hosted runner** (as in `9-cicd`), with GitHub-hosted runners only as a fallback.

## Decision

We use option 4, with four workflows:

| Workflow | Trigger | Runner | What it does |
|---|---|---|---|
| `ci.yaml` | every pull request to `main` | self-hosted* | lint, all tests with coverage ≥ 90 % (ADR-011), Helm lint + schema check (single node and zones), alert-rule check, Docker builds |
| `pr-title.yaml` | pull request opened, edited or updated | self-hosted* | PR title follows Conventional Commits (ADR-010); a few seconds, re-runs on title edits without re-running the tests |
| `release.yaml` | push to `main` | self-hosted* | computes the version (ADR-010), creates tag + GitHub Release (REST API with curl), then calls CD |
| `cd.yaml` | after a release, manual, or hourly | self-hosted | carbon gate (ADR-012), build images with the version tag, `helm upgrade --atomic`, smoke test, rollback |

\* The runner comes from the repository variable `RUNNER` (default `self-hosted`). If the runner laptop is off, setting `RUNNER=ubuntu-latest` moves CI, PR title and release to GitHub's machines without a code change. CD always needs the self-hosted runner, because it deploys to the local cluster.

Details that make the workflows work on our Mac as well as on Linux:

- Each job creates its own Python virtual environment and deletes it at the end, as in `9-cicd`, so nothing is installed into the runner's Python.
- Services in the cluster are reached through `kubectl proxy` (`scripts/with_proxy.sh`). On macOS with minikube's Docker driver, the minikube IP and NodePorts can't be reached from the host.
- The same CI checks run without GitHub with `scripts/ci_local.sh`, before pushing or for a demo.

## Trade-offs

**Advantages**
- Same setup as the course: tests, inference and deployment run on our own machine; code, data and models stay local.
- Deploys happen only from released versions, with the exact tagged code.
- Failed deploys are rolled back automatically: `helm --atomic` if pods do not get ready, `helm rollback` if the smoke test fails.
- Two status checks ("CI passed", "PR title") can be required by branch protection.
- If the laptop is off, one repository variable moves the checks to GitHub's machines.

**Disadvantages**
- The runner must be installed and running. While it is off, pull requests wait (or we switch `RUNNER`).
- One runner runs jobs one after another, so a PR takes longer than with parallel cloud machines.
- The runner machine needs Python 3, Docker, Helm, kubectl, minikube and curl in the runner's PATH.
- On a Mac without admin rights CodeCarbon has no hardware power sensor and only estimates CI energy.

**Sustainability**

- A new push to the same pull request cancels the outdated CI run.
- On our own machine, Docker's layer cache and pip's download cache are kept between runs, so unchanged parts are not rebuilt.
- Documentation-only changes create no release and no deploy.
- The test run is measured with CodeCarbon and the result is uploaded with each run.
- Old images in minikube are removed after each deploy.
- No cloud machine is started for each check; the laptop that is already running does the work.

## Consequences

- Repository settings needed once:
  - branch protection on `main` (require "CI passed" and "PR title")
  - allow only squash merging
  - secret `POSTGRES_PASSWORD`
  - workflow permissions "read and write"
  - optional variable `RUNNER`
- Runner setup: install it as in `9-cicd` (`./config.sh`, then `./svc.sh install`). On the Mac, add `~/.docker/bin` and `~/.local/bin` to `actions-runner/.path`.
