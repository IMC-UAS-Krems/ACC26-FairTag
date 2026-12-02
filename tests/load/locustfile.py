"""Load test for N2 and the latency SLOs S2 / S3 (owner: Lucía).

Not a pytest test: Locust is not a project dependency, it runs with uvx.

    kubectl port-forward svc/fairtag-api 8000:8000
    FAIRTAG_API_KEYS=<key1>,<key2> uvx locust -f tests/load/locustfile.py --host http://localhost:8000

Then open http://localhost:8089, or run headless and keep the numbers:

    ... --headless -u 50 -r 5 -t 10m --csv results/n2-1-replica

What to read in the results (p95 column):
  - S2: GET /audits/{id} and /report p95 < 2 s   (Reader: every user except the 2 Auditors)
  - POST /audits: mostly cache hits, because only the first audit of a catalogue
    version runs the matching (ADR-004). It shows what the cache saves (N5), not S3.
  - S3 (a new score in < 2 min): read the p95 of fairtag_matching_duration_seconds
    in Prometheus, or time the first POST /audits after a fresh import.
N2: run it once per replica count (1, 2, 3) and per catalogue size (up to
10,000 products). The keys are the ones in values.local.yaml (one per brand).
"""

import os
import random

from locust import HttpUser, between, task

KEYS = [key for key in os.environ.get("FAIRTAG_API_KEYS", "").split(",") if key]
# (key, audit id) from POST answers; shared by all users of this process, so readers have ids to read.
AUDIT_IDS: list[tuple[str, str]] = []
AUDIT_TIMEOUT_S = 300  # a new audit runs the LLM matching synchronously (S3 allows 2 min)


class FairTagUser(HttpUser):
    abstract = True

    def on_start(self) -> None:
        if not KEYS:
            raise RuntimeError("set FAIRTAG_API_KEYS=<key1>,<key2> (the keys from values.local.yaml)")
        self.key = random.choice(KEYS)

    def start_audit(self) -> None:
        # 200 = complete (GREEN or cache hit), 202 = report pending or "running": all a success.
        with self.client.post(
            "/audits", headers={"X-API-Key": self.key}, timeout=AUDIT_TIMEOUT_S, catch_response=True
        ) as resp:
            if resp.status_code not in (200, 202):
                resp.failure(f"status {resp.status_code}: {resp.text[:200]}")
                return
            audit_id = resp.json().get("audit_id")  # "running" has none: the other Auditor is matching
            if audit_id:
                AUDIT_IDS.append((self.key, audit_id))


class Auditor(FairTagUser):
    """Starts audits. The first one per catalogue version runs the matching; later ones are cache hits."""

    fixed_count = 2  # always 2, whatever -u is: the rest are Readers
    wait_time = between(30, 60)

    @task
    def audit(self) -> None:
        self.start_audit()


class Reader(FairTagUser):
    """Reads saved audits and reports, like the frontend's result page."""

    wait_time = between(1, 3)

    @task(2)
    def read_audit(self) -> None:
        self.read("/audits/{id}", "/audits/{}")

    @task(1)
    def read_report(self) -> None:
        self.read("/audits/{id}/report", "/audits/{}/report")

    def read(self, name: str, path: str) -> None:
        mine = [audit_id for key, audit_id in AUDIT_IDS if key == self.key]
        if not mine:
            return  # wait for an Auditor: on AMBER/RED every POST reruns the matching, so readers never start audits
        # name groups all ids into one row of the statistics
        with self.client.get(
            path.format(random.choice(mine)), headers={"X-API-Key": self.key}, name=name, catch_response=True
        ) as resp:
            if resp.status_code not in (200, 202):
                resp.failure(f"status {resp.status_code}")
