# ADR-007: Containers on Kubernetes (minikube), deployed with Helm

- **Status:** Accepted
- **Date:** 23.11.2026
- **Implementation (28.11.2026):** Done. One Dockerfile per service (`services/*/Dockerfile`) and the Helm chart `charts/fairtag`, deployed and tested on minikube. Not yet: the frontend (no app yet).

## Context

FairTag has several parts with different needs: a stateless API that should scale (N2), a database that must keep its data (N4), two LLMs where the large one must be switched off on a dirty grid, a periodic job, and monitoring. The course requires deployment to Kubernetes and dynamic behaviour such as redeployment. The LLMs must run locally (Ollama), so their energy can be measured.

## Options

1. **Serverless functions** (scale to zero per request). Good for bursty load, but local LLMs with GBs of weights don't fit, and cold starts would break SLO S3.
2. **Docker Compose only.** Simple, but no autoscaling, no rolling updates and no way to scale one deployment from inside the system.
3. **Containers on Kubernetes (minikube), raw YAML manifests** (`kubectl apply`, as in the course examples).
4. **Containers on Kubernetes (minikube), packaged as a Helm chart.**

## Decision

We use option 4.

- One Docker image per own service (`services/api`, `services/carbon`, `services/scaler`), Python 3.12 slim, non-root user, version baked in (`APP_VERSION`, shown on `/health`).
- Ollama and PostgreSQL use their official images.
- One Helm chart, `charts/fairtag`, renders all objects. Every value that can change (models, ports, thresholds, resources) is in `values.yaml`.
- Docker Compose stays for local development without Kubernetes.

## Trade-offs

**Advantages**
- Each workload gets the right Kubernetes object: Deployment + HorizontalPodAutoscaler for the API (1–3 replicas), StatefulSet for the database, CronJob for queued reports, and a Deployment for `llm-large` that can be scaled to 0.
- Rolling updates with readiness probes and `maxUnavailable: 0` keep the API available during deploys (S1).
- Helm gives versioned releases: `helm upgrade --set image.tag=X.Y.Z` deploys a version and `helm rollback` undoes it (ADR-009).
- Secrets are generated or passed at install time, never stored in the repo (N3).

**Disadvantages**
- Helm templates are harder to read than plain YAML, and the team has to learn them.
- minikube on one laptop is not a real multi-region cloud; "regions" can only be simulated with node labels.
- The full stack needs about 8 GB RAM for minikube because of the two models.

**Sustainability**

Containers on a shared cluster use the hardware better than one machine per service. Resource requests and limits on every pod stop one component from taking more than it needs. The large model can be scaled to 0 (ADR-002, ADR-008). The model files and database are on persistent volumes, so nothing is downloaded again after a restart (ADR-014).

## Consequences

- Images are built inside minikube's Docker (`eval $(minikube docker-env)`) with `imagePullPolicy: Never`, as in the course; no registry is needed.
- Ports: API `30080`, carbon controller `30081`, Prometheus `30900`, Grafana `32000`.
- Fields that other components change at runtime (`replicas` of `llm-large` and of the API) are left out of the chart, so `helm upgrade` does not overwrite them.
