# Grafana dashboards (provisioned from JSON)

Every `*.json` file in this folder is loaded into Grafana (folder **FairTag**)
when the chart is deployed. No manual import is needed.

| File | Owner | Content |
|---|---|---|
| `system-health.json` | Lucía | Home dashboard: live state (carbon level, llm-large replicas and zone, audits running, services down, alerts), SLOs S1–S3 next to the carbon level, what the scaler changed, API traffic, CPU and memory per service. Carbon level changes, zone moves and scaling are marked on every graph |
| `carbon.json` | Jessica | Carbon level and intensity, llm-large zone, switches and replicas, report queue (24 h rule), audits by level and cache hit, CO₂ per audit and report (estimated, ADR-019) |
| `ai.json` | Irena | Matching confidence, duration, model used, score distribution |

## Add or change a dashboard

1. Open Grafana: `http://$(minikube ip):32000` on Linux, or run `scripts/open_ports.sh` and open
   `http://localhost:3000` on macOS (user `admin`; the password is in the cluster:
   `kubectl get secret fairtag-secrets -n fairtag -o jsonpath='{.data.GRAFANA_ADMIN_PASSWORD}' | base64 -d`).
2. Build or edit the dashboard in the UI. Use the data source **Prometheus**.
3. Dashboard settings → **JSON Model** → copy it into a file here, e.g. `carbon.json`.
   Give it a fixed `"uid"` (e.g. `"fairtag-carbon"`) so links stay stable.
4. Open a PR. CI checks the chart; after the merge, CD deploys it and Grafana restarts
   with the new dashboard.

Use metric names agreed in the team (see the README "Shared" interfaces).
