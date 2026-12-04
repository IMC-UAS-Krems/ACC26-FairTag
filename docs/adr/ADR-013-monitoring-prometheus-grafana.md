# ADR-013: Monitoring with Prometheus and Grafana, provisioned from the repository

- **Status:** Accepted
- **Date:** 23.11.2026
- **Implementation (01.12.2026):** Done: Prometheus and Grafana in the chart, the system-health dashboard, 6 alert rules, the report-queue metrics (#7, exposed by the API's `/metrics`), the carbon dashboard (`carbon.json`, #19), the AI dashboard (`ai.json`, #12) and a Pushgateway for the CodeCarbon footprint of every CI run (03.12.2026) and for the report CronJob's counters (#37).

## Context

We need metrics and dashboards for system health, AI behaviour and carbon (F8), and alerts when SLOs are at risk. Three people add metrics and panels. For the demo, the dashboards must be ready right after a deploy, without clicking through the Grafana UI.

## Options

1. **Prometheus + Grafana set up by hand** (as in the course example `5-kafka-grafana`). Quick to try, but dashboards are lost when the pod restarts and are not versioned.
2. **kube-prometheus-stack (Prometheus Operator).** Very complete, but heavy for a laptop (many components, lots of memory).
3. **Prometheus + Grafana from the course example, inside our Helm chart, with config, alert rules and dashboards stored in the repository.**

## Decision

We use option 3.

- **Scraping:** Prometheus (v2.45.0, as in the course) scrapes every pod with the annotation `prometheus.io/scrape: "true"`. A new service only needs the annotation and a `/metrics` endpoint.
- **Least privilege:** Prometheus may only read (`get`, `list`, `watch`) pods, services and endpoints in the `fairtag` namespace, to find its scrape targets (Role instead of the example's ClusterRole). It cannot change anything.
- **Alert rules** in `charts/fairtag/files/prometheus/alert-rules.yml`: HighApiLatency (p95 of the read routes > 2 s for 5 min, S2; `POST /audits` runs the matching and has its own target, S3), HighApiErrorRate (> 5 % 5xx), ReportQueueGrowing, PendingReportTooOld (> 24 h), ServiceDown, ScalerErrors.
- **Grafana** (10.4.2) gets the Prometheus data source and all `charts/fairtag/dashboards/*.json` at startup. Each person exports their dashboard as JSON into that folder (system health: Lucía, carbon: Jessica, AI: Irena).
- The Grafana admin password is generated on install and stored in a Secret (the example used `admin`).
- CI checks the alert rules with `promtool` and the dashboard files for valid JSON.

## Trade-offs

**Advantages**
- Dashboards and alerts are versioned, reviewed in pull requests and deployed by CD.
- Light enough for minikube (about 400 MiB requested for both).
- Same tools as in the course.

**Disadvantages**
- No Alertmanager: alerts are visible in Prometheus and Grafana, but nobody is notified by e-mail or chat.
- Prometheus stores data in an `emptyDir`, so metrics are lost if its pod restarts (retention 7 days otherwise).
- Changes made in the Grafana UI are lost unless they are exported to the repository.
- No node/container CPU metrics (would need kube-state-metrics or cAdvisor scraping).
- The Pushgateway keeps only the last pushed value per job, in memory (no persistence): after a restart of its pod the CI row in Grafana is empty until the next CI run pushes again. Earlier values stay in Prometheus (7 days, while the Prometheus pod runs).

**Sustainability**

One scrape every 5 s for a few targets is a very small load. The dashboards make the carbon behaviour visible (level, `llm-large` replicas, gCO₂e per audit), which we need to show the CO₂ saving.

## Consequences

- Metric names are a team interface: `fairtag_http_requests_total`, `fairtag_http_request_duration_seconds`, `carbon_intensity_gco2_per_kwh`, `carbon_level`, `carbon_zone_switches_total`, `fairtag_scaler_desired_replicas`, `fairtag_scale_requests_total`, `fairtag_scaler_zone`. `fairtag_pending_reports` and `fairtag_oldest_pending_report_age_seconds` (needed by two alerts) are set by `reports.update_queue_metrics` (#7), which the API's `/metrics` calls on every scrape (the report CronJob pod lives too short to be scraped). If the database does not answer, the scrape still succeeds and the two gauges keep their last value.
- The `path` label of the HTTP metrics is the route template (`/audits/{audit_id}`), or `unmatched` for unknown URLs, so audit ids and scanners cannot create one time series per URL.
- Failed reports: a report that failed 3 times gets the status `failed` in the database (ADR-024), so it is visible in `GET /audits` and in the frontend, and its attempts and last error are stored with the audit. It also leaves the queue, so `PendingReportTooOld` does not fire because of it. We decided against an extra `fairtag_failed_reports` gauge for now.
- **Batch jobs and the Pushgateway.** A CI run ends before Prometheus can scrape it. CI therefore pushes its CodeCarbon result (`scripts/push_emissions.py`: `fairtag_ci_co2_grams`, `fairtag_ci_energy_wh`, `fairtag_ci_duration_seconds`, job `ci-tests`) to a Pushgateway in the cluster, through `kubectl proxy`. Prometheus scrapes the Pushgateway with `honor_labels`, and the system-health dashboard has a row "CI pipeline footprint (CodeCarbon, measured)". A push that fails (e.g. CI on GitHub's machines, no cluster) only gives a warning. The report CronJob has the same problem and pushes its counters at the end of every run (`fairtag.worker.push_metrics`: `fairtag_energy_wh_total`, `fairtag_co2_grams_total`, `fairtag_co2_grams_per_run`, `fairtag_report_failures_total`, `fairtag_report_comment_fallbacks_total`, job `report-worker`).
- The "Monitoring alert" sequence diagram shows the flow from scrape to alert to resolution.
