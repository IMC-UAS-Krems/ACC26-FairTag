# ADR-014: Persistent volumes for the database and the model cache

- **Status:** Accepted
- **Date:** 23.11.2026
- **Implementation (28.11.2026):** Done: persistent volumes for PostgreSQL and the model cache in the chart. Not yet: the persistence test (N4) on the cluster.

## Context

Pods in Kubernetes can be restarted or moved at any time: during deploys, rollbacks, crashes, or when `llm-large` is scaled to 0 and back. No catalogue or result may be lost (N4). The LLM weights are large (about 0.4 GB small, 2 GB large), and Ollama does not include them in its image.

## Options

1. **No volumes.** Simplest, but the database is empty after every restart and the models are downloaded again every time a pod starts.
2. **Bake the models into a custom image.** No download at start, but huge images, and every image rebuild copies gigabytes.
3. **PersistentVolumeClaims:** a StatefulSet with a volume for PostgreSQL, and one volume per Ollama deployment as model cache.

## Decision

We use option 3.

- **PostgreSQL:** StatefulSet with a 1 GiB volume (`volumeClaimTemplates`), a stable name `postgres-0`, and readiness/liveness checks with `pg_isready`.
- **Ollama:** `llm-small-models` (2 GiB) and `llm-large-models` (5 GiB). At startup the container pulls its model, which takes no time if it is already on the volume. A pod is "Ready" only once the model is on disk.
- The model volumes are kept on `helm uninstall` (`helm.sh/resource-policy: keep`).
- Deployments with a volume use the `Recreate` strategy, because the volumes can only be attached to one pod at a time (ReadWriteOnce).

## Trade-offs

**Advantages**
- No data lost after restarts, upgrades or rollbacks (N4); we test this explicitly.
- Switching `llm-large` back on after RED only loads the model into memory; it is not downloaded again.
- Small images and fast builds.

**Disadvantages**
- `Recreate` means a short gap when `llm-small` or `llm-large` is updated (the API uses the other model meanwhile).
- On minikube the volumes are local to one node, so a pod cannot move to another node with its data. For the zone switch, `llm-large` therefore uses a cache folder per zone node instead of a volume, and the database stays pinned to the core node (ADR-016).
- Volumes use laptop disk space (about 8 GiB in total).

**Sustainability**

Downloading 2 GB every time the large model is switched on would cost network energy and time on every GREEN phase. With the cache it is downloaded once.

## Consequences

- Persistence test (N4): insert catalogues, delete the PostgreSQL pod and redeploy, then check that all rows are still there.
- `POSTGRES_PASSWORD` must never change after the first install, because PostgreSQL only reads it when the volume is created.
