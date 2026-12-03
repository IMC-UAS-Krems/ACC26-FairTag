#!/usr/bin/env bash
# Multi-node minikube for the zone switch (docs/carbon/carbon-design.md, section 5).
#
#   node "minikube"                 core: API, DB, small model, carbon, scaler, monitoring
#                                   (no zone label; our images are built here)
#   node "minikube-m02", "-m03" ... one node per zone (label zone=AT, zone=NO, ...);
#                                   only llm-large runs there and moves between them
#
# Usage:
#   scripts/minikube_zones.sh                         # zones AT and NO, 3 nodes x 4 GB
#   ZONES="AT NO PL" MEMORY=4g scripts/minikube_zones.sh
#
# minikube gives every node the same CPUs/memory. Each zone node needs room for
# llm-large (~2.5 GiB); the core node for everything else (~3 GiB).
# If a minikube cluster already exists, delete it first: minikube delete
set -euo pipefail

read -r -a ZONES <<< "${ZONES:-AT NO}"
MEMORY="${MEMORY:-4g}" # per node
CPUS="${CPUS:-2}"      # per node
LABEL="${ZONE_LABEL:-zone}"
NODES=$(( ${#ZONES[@]} + 1 ))

if minikube status >/dev/null 2>&1; then
  echo "A minikube cluster is already running. Run 'minikube delete' first." >&2
  exit 1
fi

echo "Starting minikube with $NODES nodes ($CPUS CPUs, $MEMORY each) for zones: ${ZONES[*]}"
minikube start --nodes "$NODES" --cpus "$CPUS" --memory "$MEMORY"
minikube addons enable metrics-server

# Worker nodes are called minikube-m02, minikube-m03, ...
for i in "${!ZONES[@]}"; do
  node=$(printf 'minikube-m%02d' $((i + 2)))
  kubectl label node "$node" "$LABEL=${ZONES[$i]}" --overwrite
done
kubectl get nodes -L "$LABEL"

names_json=$(printf '"%s",' "${ZONES[@]}")
names_json="[${names_json%,}]"

cat <<EOF

Done. Build the images on the core node and install FairTag with zones:

  # (minikube docker-env does not work on a multi-node cluster)
  for s in api carbon scaler frontend; do minikube image build -n minikube -t fairtag-\$s:0.0.0-dev "\$PWD/services/\$s"; done
  helm upgrade --install fairtag charts/fairtag -n fairtag --create-namespace \\
    --set secrets.postgresPassword=<choose one> \\
    --set zones.enabled=true --set-string zones.label=$LABEL \\
    --set-json 'zones.names=$names_json' --set-string zones.initial=${ZONES[0]}

Watch where llm-large runs:  kubectl get pods -n fairtag -o wide -l app=llm-large -w
EOF
