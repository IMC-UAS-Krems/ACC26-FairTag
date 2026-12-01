#!/usr/bin/env bash
# Make the FairTag services reachable on localhost (for the browser).
# Needed on macOS with minikube's Docker driver, where the NodePorts
# ($(minikube ip):30080, :32000, ...) are not reachable. On Linux the NodePorts work too.
#
#   Frontend     http://localhost:8501
#   API          http://localhost:8000/docs
#   Carbon       http://localhost:8001/docs
#   Scaler       http://localhost:8002/docs   (for scripts/carbon_demo.py)
#   Prometheus   http://localhost:9090
#   Grafana      http://localhost:3000   (user admin, password: see README)
#
# Stop with Ctrl+C.
set -euo pipefail
NS="${FAIRTAG_NAMESPACE:-fairtag}"

kubectl port-forward -n "$NS" svc/fairtag-frontend 8501:8501 &
kubectl port-forward -n "$NS" svc/fairtag-api 8000:8000 &
kubectl port-forward -n "$NS" svc/carbon-controller 8001:8000 &
kubectl port-forward -n "$NS" svc/scaler 8002:8000 &
kubectl port-forward -n "$NS" svc/prometheus 9090:9090 &
kubectl port-forward -n "$NS" svc/grafana 3000:3000 &
trap 'kill $(jobs -p) 2> /dev/null || true' EXIT INT TERM

echo "Frontend http://localhost:8501 | API http://localhost:8000/docs | Carbon http://localhost:8001/docs | Scaler http://localhost:8002/docs | Prometheus http://localhost:9090 | Grafana http://localhost:3000"
echo "Press Ctrl+C to stop."
wait
