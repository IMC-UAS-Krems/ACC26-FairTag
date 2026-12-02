#!/usr/bin/env bash
# Run the same checks as .github/workflows/ci.yaml (and pr-title.yaml) on your
# own machine, without GitHub. Use it before pushing, or to show the pipeline.
#
#   scripts/ci_local.sh                                 # all CI checks
#   scripts/ci_local.sh "feat(api): add audit endpoint" # ... plus the PR title check
#
# Needs: python3, helm. Docker (running) for the alert-rule check and the image
# builds; without Docker those two steps are skipped and the script says so.
set -euo pipefail
cd "$(dirname "$0")/.."

VENV=.venv
FAILED=()
SKIPPED=()
step() { printf '\n\033[1m== %s\033[0m\n' "$*"; }
run() { # run "<name>" <command...>: record failure, keep going
  local name=$1; shift
  if "$@"; then echo "OK   $name"; else echo "FAIL $name"; FAILED+=("$name"); fi
}

step "Python environment ($VENV)"
[ -d "$VENV" ] || python3 -m venv "$VENV"
"$VENV/bin/pip" install -q --only-binary=cryptography -r requirements-dev.txt

step "Lint"
run "ruff check" "$VENV/bin/ruff" check .
run "ruff format" "$VENV/bin/ruff" format --check .

step "Tests with coverage gate (>= 90 %)"
run "pytest --cov" "$VENV/bin/pytest" --cov

step "Helm chart (single node and zones)"
TMP=$(mktemp -d)
trap 'rm -rf "$TMP"' EXIT
run "helm lint" helm lint charts/fairtag --set secrets.postgresPassword=ci
run "render + validate" bash -c "helm template fairtag charts/fairtag -n fairtag --set secrets.postgresPassword=ci > '$TMP/r.yaml' && '$VENV/bin/kubernetes-validate' -k 1.31.0 --strict '$TMP/r.yaml' > /dev/null"
run "render + validate (zones)" bash -c "helm template fairtag charts/fairtag -n fairtag --set secrets.postgresPassword=ci --set zones.enabled=true > '$TMP/z.yaml' && '$VENV/bin/kubernetes-validate' -k 1.31.0 --strict '$TMP/z.yaml' > /dev/null"

step "Dashboards (valid JSON)"
for f in charts/fairtag/dashboards/*.json; do run "$f" python3 -m json.tool "$f" > /dev/null; done

if docker info > /dev/null 2>&1; then
  step "Alert rules (promtool)"
  run "promtool check rules" docker run --rm -v "$PWD/charts/fairtag/files/prometheus:/rules:ro" \
    --entrypoint promtool prom/prometheus:v2.45.0 check rules /rules/alert-rules.yml
  step "Docker builds"
  for s in api carbon scaler frontend; do
    run "docker build $s" docker build -q -t "fairtag-$s:ci" "services/$s"
  done
else
  SKIPPED+=("alert rules (promtool)" "docker builds")
fi

if [ $# -gt 0 ]; then
  step "PR title"
  run "PR title" "$VENV/bin/python" scripts/check_commits.py "$1"
fi

step "Summary"
for s in "${SKIPPED[@]+"${SKIPPED[@]}"}"; do echo "SKIPPED $s (Docker is not running)"; done
if [ ${#FAILED[@]} -gt 0 ]; then
  printf 'FAILED: %s\n' "${FAILED[@]}"
  exit 1
fi
echo "All checks passed - same result as the \"CI passed\" check."
