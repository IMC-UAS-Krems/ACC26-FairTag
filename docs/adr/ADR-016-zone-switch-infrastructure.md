# ADR-016: Infrastructure for moving the large model between zones

- **Status:** Accepted
- **Date:** 23.11.2026
- **Implementation (28.11.2026):** Done: `scripts/minikube_zones.sh`, `zones.enabled` in the chart and `POST /move` in the scaler; the Carbon Controller's Zone Selector uses it.
- **First full run (02.12.2026, screen recordings):** three-node minikube (core node, `minikube-m02` with `zone=AT`, `minikube-m03` with `zone=NO`), carbon values set with `POST /carbon/simulate`. RED switched `llm-large` off and GREEN switched it on again; when NO became clearly greener, the Carbon Controller called `POST /move` and Kubernetes started the new `llm-large` pod on the NO node while the old pod was still running on the AT node (rolling update, `maxUnavailable: 0`). Afterwards Grafana showed `llm-large` with 1 replica in zone NO and API availability 100 %. The same flow with docker compose (scaler in dry-run) is in the SLO test report and in Jessica's demo video.

## Context

The Carbon Controller should not only decide *when* and *with which model* FairTag runs, but also *where*: it moves `llm-large` to the zone (country) with the cleanest electricity (`carbon-design.md`, section 5). The decision rules belong to the Carbon Controller (Jessica). This ADR covers what the infrastructure must provide so a move is possible, safe and does not waste energy.

Problems to solve:

- minikube normally has one node, so there is nowhere to move to.
- The model cache of `llm-large` is a PersistentVolume, and on minikube a volume belongs to one node. After a move, the 2 GB model would be downloaded again every time.
- Our images are built inside minikube's Docker on the first node only (course setup), so other nodes can't start our own services.
- The service should keep answering during a move.

## Options

1. **One node, zones only simulated in the Carbon Controller.** No real move, so nothing to measure and nothing to show for "dynamic redeployment".
2. **Multi-node minikube, shared storage for the model** (NFS / ReadWriteMany). One cache for all zones, but an NFS server is one more component to run and is slow for large model files.
3. **Multi-node minikube, one node per zone, a separate model cache folder on each zone node.**

## Decision

We use option 3.

- `scripts/minikube_zones.sh` starts minikube with one core node plus one node per zone and labels the nodes `zone=AT`, `zone=NO`, ... (default: AT and NO; `ZONES="AT NO PL"` for three).
- With `zones.enabled=true` in the Helm chart:
  - `llm-large` may only run on zone nodes (required node affinity), starting in `zones.initial`.
  - Its model cache is a folder on each zone node (`/data/fairtag/ollama/large`, hostPath). The model is downloaded once per zone; moving back to a zone reuses the cached copy.
  - It uses a rolling update (`maxSurge: 1`, `maxUnavailable: 0`). On a move, the new pod in the new zone must be Ready (model on disk) before the old pod stops, so `llm-large` keeps serving.
  - Every other pod stays on the core node. This is where our images are built and where the database volume lives (N4).
- The scaler gets `POST /move {"deployment": "llm-large", "zone": "NO"}`. It sets `nodeSelector: {zone: NO}` on the deployment, and RBAC allows `patch` on that one deployment.
  - Only zones from the configured list are accepted.
  - A move is refused (409) while the previous one is still rolling out.
  - Moving to the current zone changes nothing.
- `GET /scale/llm-large` returns `zone` and `rollout_complete`, so the switch time can be measured (N8, SLO S6).
- The zone list is also in the shared config (`FAIRTAG_ZONES`, `FAIRTAG_ZONE_LABEL`, `FAIRTAG_INITIAL_ZONE`), so the Carbon Controller does not hard-code it.
- The nodeSelector is not part of the Helm chart. It belongs to the scaler at runtime, so `helm upgrade` never moves the model back.

## Trade-offs

**Advantages**
- A real, measurable redeployment between nodes, triggered by the carbon signal.
- No second download when moving back to a zone the model already ran in.
- No downtime of `llm-large` during a move (rolling update), and `llm-small` keeps serving anyway.
- Least privilege stays: only the scaler can move, only `llm-large`, only to known zones.

**Disadvantages**
- Needs more RAM: minikube gives each node the same size (default 3 nodes × 4 GB).
- The first move to a new zone still downloads the model once (about 2 GB) and takes several minutes.
- hostPath volumes are tied to minikube's node folders; in a real cloud each zone would have its own storage or registry cache.
- RBAC cannot limit a `patch` to the nodeSelector field. The scaler code only sends that field, but the permission itself is wider than "scale".
- During a move two `llm-large` pods run for a short time, on two different nodes.

**Sustainability**

The move itself costs energy: starting a pod, loading the model, and the first download per zone. The Carbon Controller's rules account for this (move only if the other zone is at least 50 gCO₂/kWh better, two readings in a row, at most one move every 15 minutes). The per-zone cache makes later moves cheap. We measure the switch time and the gCO₂e of a move separately.

## Consequences

- Demo setup: `scripts/minikube_zones.sh`, then `helm upgrade --install ... --set zones.enabled=true` (the script prints the full command).
- The zone names in the Helm values must match the node labels. Quote them in YAML, because an unquoted `NO` means `false`.
- Jessica's controller calls `POST /move` with the scaler token, like `POST /scale`.
- Grafana shows the current zone, the zone over time and move requests. The scaler's `ScalerErrors` alert also covers failed moves.
- Single-node installs stay as before (`zones.enabled=false`, the default): PersistentVolume cache, `Recreate`, `POST /move` disabled.
