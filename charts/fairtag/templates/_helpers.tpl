{{/* Labels on every object: who manages it and which version is running. */}}
{{- define "fairtag.labels" -}}
app.kubernetes.io/part-of: fairtag
app.kubernetes.io/managed-by: {{ .Release.Service }}
app.kubernetes.io/version: {{ include "fairtag.tag" . | quote }}
helm.sh/chart: {{ printf "%s-%s" .Chart.Name .Chart.Version }}
{{- end }}

{{/* Image tag: --set image.tag=X.Y.Z from CD, otherwise the chart's appVersion. */}}
{{- define "fairtag.tag" -}}
{{- .Values.image.tag | default .Chart.AppVersion -}}
{{- end }}

{{/* Restart pods when the shared config or secret changes (Helm doesn't do it by itself). */}}
{{- define "fairtag.configChecksums" -}}
checksum/config: {{ include (print .Template.BasePath "/config.yaml") . | sha256sum }}
{{- end }}

{{/*
A secret value that is generated once and then kept:
  1. the value from values.yaml, if set
  2. otherwise the value already stored in the cluster's fairtag-secrets
     (lookup), so upgrades don't change it
  3. otherwise a new random 32-character string (first install)
Usage: include "fairtag.keptSecret" (dict "root" . "key" "SCALER_TOKEN" "value" .Values.x)
*/}}
{{- define "fairtag.keptSecret" -}}
{{- $existing := (lookup "v1" "Secret" .root.Release.Namespace "fairtag-secrets") | default dict -}}
{{- $stored := get ($existing.data | default dict) .key | b64dec -}}
{{- .value | default $stored | default (randAlphaNum 32) -}}
{{- end }}

{{/*
An optional secret value (e.g. an external API key): like keptSecret, but
never generated. Empty in values and nothing stored yet -> "".
Usage: include "fairtag.optionalSecret" (dict "root" . "key" "ELECTRICITYMAPS_API_KEY" "value" .Values.x)
*/}}
{{- define "fairtag.optionalSecret" -}}
{{- $existing := (lookup "v1" "Secret" .root.Release.Namespace "fairtag-secrets") | default dict -}}
{{- $stored := get ($existing.data | default dict) .key | b64dec -}}
{{- .value | default $stored -}}
{{- end }}

{{/* DB credentials + DATABASE_URL for api and worker. $(VAR) is expanded by Kubernetes. */}}
{{- define "fairtag.dbEnv" -}}
- name: POSTGRES_USER
  valueFrom:
    secretKeyRef:
      name: fairtag-secrets
      key: POSTGRES_USER
- name: POSTGRES_PASSWORD
  valueFrom:
    secretKeyRef:
      name: fairtag-secrets
      key: POSTGRES_PASSWORD
- name: DATABASE_URL
  value: postgresql://$(POSTGRES_USER):$(POSTGRES_PASSWORD)@postgres:5432/{{ .Values.postgres.database }}
{{- end }}

{{/*
Multi-node (zones) only: keep a pod on the core node. Needed because
- our images are built inside the core node's Docker (minikube image build -n minikube),
  the other nodes don't have them (imagePullPolicy: Never)
- node-local volumes (postgres) must not end up on another node
The zone nodes then only run llm-large. Empty on a single-node cluster.
*/}}
{{- define "fairtag.coreNodeSelector" -}}
{{- if .Values.zones.enabled }}
nodeSelector:
  kubernetes.io/hostname: {{ .Values.zones.coreNode }}
{{- end }}
{{- end }}

{{/* Pod annotations of our own services: scraped by Prometheus, restarted on config change. */}}
{{- define "fairtag.podAnnotations" -}}
prometheus.io/scrape: "true"
prometheus.io/path: "/metrics"
prometheus.io/port: "8000"
{{ include "fairtag.configChecksums" . }}
{{- end }}

{{/* Pod defaults of our own services: non-root, and on the core node in zone mode. */}}
{{- define "fairtag.podDefaults" -}}
securityContext:
  runAsNonRoot: true
{{- include "fairtag.coreNodeSelector" . }}
{{- end }}

{{/* Standard HTTP probes on /health for our own services. */}}
{{- define "fairtag.httpProbes" -}}
readinessProbe:
  httpGet:
    path: /health
    port: 8000
  periodSeconds: 5
livenessProbe:
  httpGet:
    path: /health
    port: 8000
  initialDelaySeconds: 10
  periodSeconds: 15
{{- end }}
