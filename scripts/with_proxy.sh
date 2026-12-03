#!/usr/bin/env bash
# Run a command while the FairTag services are reachable through `kubectl proxy`.
#
# Why: on macOS with minikube's Docker driver, the minikube IP and its NodePorts
# (30080, 30081, ...) are not reachable from the Mac. Going through the
# Kubernetes API server works everywhere kubectl works (Mac and Linux), needs
# no open ports, and the proxy is stopped again when the command ends.
#
# Exports for the command:
#   FAIRTAG_API_URL     e.g. "$FAIRTAG_API_URL/health"
#   FAIRTAG_CARBON_URL  e.g. "$FAIRTAG_CARBON_URL/carbon/status"
#   FAIRTAG_PUSHGATEWAY_URL  CI pushes its CodeCarbon footprint here (scripts/push_emissions.py)
#
# Usage: scripts/with_proxy.sh bash -c 'curl -fsS "$FAIRTAG_API_URL/health"'
set -euo pipefail

NS="${FAIRTAG_NAMESPACE:-fairtag}"
PORT="${PROXY_PORT:-8099}"

kubectl proxy --port="$PORT" > /dev/null 2>&1 &
PROXY_PID=$!
trap 'kill "$PROXY_PID" 2> /dev/null || true' EXIT

for _ in $(seq 1 20); do
  curl -fs "http://127.0.0.1:$PORT/version" > /dev/null 2>&1 && break
  sleep 0.5
done

BASE="http://127.0.0.1:$PORT/api/v1/namespaces/$NS/services"
export FAIRTAG_API_URL="$BASE/http:fairtag-api:8000/proxy"
export FAIRTAG_CARBON_URL="$BASE/http:carbon-controller:8000/proxy"
export FAIRTAG_PUSHGATEWAY_URL="$BASE/http:pushgateway:9091/proxy"

"$@"
