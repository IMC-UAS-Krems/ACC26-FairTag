# ADR-007: Containers on Kubernetes (minikube), deployed with Helm, state on persistent volumes

- **Status:** Accepted
- **Date:** 23.11.2026 (ADR-014 on persistent volumes merged into this ADR on 29.11.2026)
- **Implementation (03.12.2026):** Done. One Dockerfile per service (`services/*/Dockerfile`) and the Helm chart `charts/fairtag` with the persistent volumes for PostgreSQL and the model caches. Deployed and run on minikube, on one node and on three nodes in zone mode (02.12.2026, ADR-016).

## Context

FairTag has several parts with different needs: a stateless API that should scale (N2), a database that must keep its data (N4), two LLMs where the large one must be switched off on a dirty grid, a periodic job, and monitoring. The course requires deployment to Kubernetes and dynamic behaviour such as redeployment. The LLMs must run locally (Ollama), so their energy can be measured.

Pods can be restarted or moved at any time (deploys, rollbacks, crashes, `llm-large` scaled to 0 and back), but no catalogue or result may be lost (N4). The model weights are large (about 0.4 GB small, 2 GB large) and are not part of the Ollama image.

## Options

1. **Serverless functions** (scale to zero per request). Good for bursty load, but local LLMs with GBs of weights don't fit, and cold starts would break SLO S3.
2. **Docker Compose only.** Simple, but no autoscaling, no rolling updates and no way to scale one deployment from inside the system.
3. **Containers on Kubernetes (minikube), raw YAML manifests** (`kubectl apply`, as in the course examples).
4. **Containers on Kubernetes (minikube), packaged as a Helm chart.**

For storage:

- **No volumes.** Simplest, but the database is empty after every restart and the models are downloaded again whenever a pod starts.
- **Models baked into a custom image.** No download at start, but huge images, and every rebuild copies gigabytes.
- **PersistentVolumeClaims:** a StatefulSet with a volume for PostgreSQL, and one volume per Ollama deployment as model cache.

## Decision

We use option 4.

- One Docker image per own service (`services/api`, `services/carbon`, `services/scaler`, `services/frontend`), Python 3.12 slim, non-root user, version baked in (`APP_VERSION`, shown on `/health`).
- Ollama and PostgreSQL use their official images.
- One Helm chart, `charts/fairtag`, renders all objects. Every value that can change (models, ports, thresholds, resources) is in `values.yaml`.
- Docker Compose stays for local development without Kubernetes.

**Storage: PersistentVolumeClaims.** All state lives in PostgreSQL, a StatefulSet (`postgres-0`) with a 1 GiB volume and `pg_isready` checks (5 s timeout, restart only after 1 minute without an answer, so a laptop CPU busy with the LLM does not restart a healthy database). Each Ollama deployment has its own model cache: `llm-small-models` (2 GiB) and `llm-large-models` (5 GiB). At startup the container pulls its model, which takes no time if it is already on the volume; the pod is Ready only once the model is on disk. The model volumes are kept on `helm uninstall`. Deployments with a volume use the `Recreate` strategy, because a ReadWriteOnce volume can only be attached to one pod at a time.

## Trade-offs

**Advantages**
- Each workload gets the right Kubernetes object: Deployment + HorizontalPodAutoscaler for the API (1–3 replicas, see the limit below), StatefulSet for the database, CronJob for queued reports, and a Deployment for `llm-large` that can be scaled to 0.
- Rolling updates with readiness probes and `maxUnavailable: 0` keep the API available during deploys (S1).
- Helm gives versioned releases: `helm upgrade --set image.tag=X.Y.Z` deploys a version and `helm rollback` undoes it (ADR-009).
- Secrets are generated or passed at install time, never stored in the repo (N3).
- No data is lost after restarts, upgrades or rollbacks (N4), and switching `llm-large` back on after RED only loads the model into memory. Images stay small and builds fast.

**Disadvantages**
- Helm templates are harder to read than plain YAML, and the team has to learn them.
- minikube on one laptop is not a real multi-region cloud; "regions" can only be simulated with node labels.
- The full stack needs about 8 GB RAM for minikube because of the two models, and the volumes about 8 GiB of disk.
- `Recreate` means a short gap when `llm-small` or `llm-large` is updated (the API uses the other model meanwhile).
- **What the API autoscaler scales, and what it does not (N2).** The HorizontalPodAutoscaler adds API replicas when the API's CPU is high: request handling, API-key checks, cache hits, saved reports and scoring. It does not make the matching faster, because the LLM work runs in the Ollama pods (one replica per tier), and `POST /audits` waits for the matching in the same request. Measured on 03.12.2026 with the generated 10,000-product catalogue (`python -m fairtag.synthetic --pairs 4651`): reading, the steps without the LLM and scoring take about 32 s on a laptop CPU, and the matching needs 296 LLM calls (batches of 10, after the same-name step). At about 10 s per call with `llm-small` on a laptop CPU (6 calls in 62 s in the SLO run), that is about 50 minutes, far above S3 (2 minutes). So FairTag handles a 10,000-product catalogue, but not within the latency SLO on a laptop. In a real deployment the Ollama deployments would get more replicas or a GPU, and a large audit would run as a background job (like the report CronJob) instead of inside the HTTP request.
- On minikube the volumes are local to one node, so a pod cannot move to another node with its data. For the zone switch, `llm-large` uses a cache folder per zone node instead of a volume, and the database stays pinned to the core node (ADR-016).

**Sustainability**

Containers on a shared cluster use the hardware better than one machine per service. Resource requests and limits on every pod stop one component from taking more than it needs. The large model can be scaled to 0 (ADR-002, ADR-008). The model files and database are on persistent volumes, so nothing is downloaded again after a restart; without the cache, 2 GB would be downloaded on every GREEN phase.

## Consequences

- Images are built inside minikube's Docker with `imagePullPolicy: Never`, as in the course; no registry is needed. By hand on a single node with `eval $(minikube docker-env)`; CD and the zone setup use `minikube image build -n minikube`, because minikube refuses `docker-env` on a multi-node cluster.
- Ports: API `30080`, carbon controller `30081`, frontend `30501`, Prometheus `30900`, Grafana `32000`.
- Fields that other components change at runtime (`replicas` of `llm-large` and of the API) are left out of the chart, so `helm upgrade` does not overwrite them.
- Persistence test (N4): count the rows, delete the PostgreSQL pod, wait until `postgres-0` is Ready again, and count again (commands and result in the README, "Reliability tests"). While the database restarts, the API answers `503` instead of `500`.
- `POSTGRES_PASSWORD` must never change after the first install, because PostgreSQL only reads it when the volume is created.
