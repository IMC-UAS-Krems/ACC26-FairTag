"""All runtime configuration comes from environment variables (owners: Lucía, Irena; ADR-007).

Every field can be overridden by the environment variable with the same name
in upper case (database_url <- DATABASE_URL). In Kubernetes they come from the
`fairtag-config` ConfigMap and the `fairtag-secrets` Secret; in docker-compose
from the `environment:` blocks. The defaults are for local development.
"""

import os
from dataclasses import dataclass, fields


@dataclass(frozen=True)
class Settings:
    app_version: str = "0.0.0-dev"
    database_url: str = "postgresql://fairtag:fairtag@localhost:5432/fairtag"
    ollama_large_url: str = "http://localhost:11435"
    ollama_small_url: str = "http://localhost:11434"
    ollama_large_model: str = "llama3.2:3b"
    ollama_small_model: str = "qwen2.5:0.5b"
    carbon_url: str = "http://localhost:8001"
    http_timeout_s: float = 5.0
    material_weights_file: str = ""  # empty = the material_weights.yaml inside the image
    report_time_budget_s: float = 1200.0  # report CronJob: no new report after 20 min (job deadline 30 min)
    # A queued report waits at most this long, then it is made with the small model (carbon-design.md).
    # The alert PendingReportTooOld (charts/fairtag/files/prometheus/alert-rules.yml) uses the same 24 h.
    max_report_wait_h: float = 24.0
    # The report CronJob lives too short to be scraped, so it pushes its metrics here (ADR-019).
    # Empty = no push (local runs, tests).
    pushgateway_url: str = ""
    api_keys: str = ""  # "key:brand,key:brand" from the fairtag-secrets Secret; empty = every audit route is 401
    # Power of the laptop while a model works, for our own energy estimate (fairtag.energy, ADR-019).
    # Rough laptop estimates, not measured values.
    llm_small_power_w: float = 10.0
    llm_large_power_w: float = 30.0


def get_settings() -> Settings:
    env = {f.name: f.type(os.environ[f.name.upper()]) for f in fields(Settings) if f.name.upper() in os.environ}
    return Settings(**env)
