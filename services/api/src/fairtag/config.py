"""All runtime configuration comes from environment variables (no hard-coded values).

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
    max_reports_per_run: int = 10  # report CronJob: oldest first, the rest waits (30 min job deadline)
    api_keys: str = ""  # "key:brand,key:brand" from the fairtag-secrets Secret; empty = every audit route is 401


def get_settings() -> Settings:
    env = {f.name: f.type(os.environ[f.name.upper()]) for f in fields(Settings) if f.name.upper() in os.environ}
    return Settings(**env)
