"""SLO test against the running cluster (owner: Jessica, docs/carbon/slo-test-report.md).

Runs T1-T6b of the SLO test report and prints the result rows for the report:

  T1  S2  saved audit and report p95 < 2 s, in GREEN, AMBER and RED      (--report-key)
  T2  S3  new audit p95 < 2 min, per level                                (--audit, once per level)
  T3  S5  matching F1 against the ground truth of the audited catalogue   (--audit ...,truth=DIR)
  T4  S1  share of successful API requests over the whole run >= 99 %
  T5  S6  RED: level RED and llm-large at 0 within 15 min
  T6  S6  greener zone: llm-large running in that zone within 15 min      (--zones)
  T6b S1  during T5 and T6: one API request every 2 s, >= 99 % successful

T7 (full report) and T8 (CO2 of a simulated day) are done by hand with Grafana, the saved report
footprints and scripts/estimate_idle_co2.py.

Before the run (see the report, "Setup"):
  - lower the Carbon Controller's check interval: helm ... --set carbon.pollIntervalS=10
  - one brand per level for T2/T3 whose catalogue has no stored audit yet (a cached audit is not
    a new audit); the synthetic catalogues in data/synthetic/ have a ground truth for T3
  - scripts/open_ports.sh in a second terminal (macOS)

  python scripts/slo_test.py --report-key KEY_A \\
      --audit GREEN,KEY_B,truth=data/synthetic/pinkprice \\
      --audit AMBER,KEY_C,truth=data/synthetic/fairline \\
      --audit RED,KEY_D,truth=data/synthetic/modehaus \\
      --scaler-token "$SCALER_TOKEN" --zones AT,NO --out slo-results.json

Exit code 0 when every target is met, 1 otherwise.
"""

import argparse
import json
import math
import sys
import threading
import time
from collections.abc import Callable
from dataclasses import asdict, dataclass, field
from pathlib import Path

import httpx

LEVEL_INTENSITY = {"GREEN": 80.0, "AMBER": 210.0, "RED": 400.0}  # inside each level's range (ADR-001)
START_INTENSITY = 100.0  # T5 starts GREEN, then jumps to 400 (report: "from 100 to 400")
ZONE_ADVANTAGE = 100.0  # T6: the target zone is 100 better than the others (rule: at least 50)
LARGE_MODEL = "llm-large"
SAVED_REQUESTS = 50  # T1: requests per level
SAVED_P95_S = 2.0  # S2
NEW_P95_S = 120.0  # S3
F1_TARGET = {"GREEN": 0.95, "AMBER": 0.90, "RED": 0.90}  # S5: large model in GREEN, small otherwise
AVAILABILITY = 0.99  # S1
RECONFIG_S = 15 * 60  # S6
PROBE_EVERY_S = 2.0  # T6b
POLL_S = 5.0  # how often T5/T6 ask for the state
HTTP_TIMEOUT_S = 10.0
AUDIT_TIMEOUT_S = 30 * 60  # one new audit may take long on a laptop CPU; S3 is checked separately


@dataclass
class Row:
    """One result row of the report table."""

    test: str
    level: str
    result: str
    target: str
    ok: bool


@dataclass
class Counter:
    """Every API request of the run (T4). A request fails on a connection error, a timeout or a 5xx."""

    ok: int = 0
    failed: int = 0
    lock: threading.Lock = field(default_factory=threading.Lock, repr=False)

    def add(self, success: bool) -> None:
        with self.lock:
            if success:
                self.ok += 1
            else:
                self.failed += 1

    @property
    def share(self) -> float:
        total = self.ok + self.failed
        return self.ok / total if total else 1.0


def p95(values: list[float]) -> float:
    """95th percentile (nearest rank); with few values this is the largest one."""
    if not values:
        raise ValueError("no values")
    ordered = sorted(values)
    return ordered[max(0, math.ceil(0.95 * len(ordered)) - 1)]


def f1(found: set[tuple[str, str]], truth: set[tuple[str, str]]) -> float:
    """F1 of the found women's/men's pairs against the ground truth."""
    correct = len(found & truth)
    if not correct:
        return 0.0
    precision, recall = correct / len(found), correct / len(truth)
    return 2 * precision * recall / (precision + recall)


def audit_pairs(audit: dict) -> set[tuple[str, str]]:
    return {(p["women_product_id"], p["men_product_id"]) for p in audit["result"]["pairs"]}


def wait_until(check: Callable[[], bool], limit_s: float, clock=time.monotonic, sleep=time.sleep) -> float | None:
    """Seconds until `check()` is true, or None if it was not true within `limit_s`."""
    start = clock()
    while True:
        if check():
            return clock() - start
        if clock() - start >= limit_s:
            return None
        sleep(POLL_S)


class Cluster:
    """The three services the test talks to. Every API call is counted for T4."""

    def __init__(self, api: str, carbon: str, scaler: str, scaler_token: str, http: httpx.Client | None = None):
        self.api, self.carbon, self.scaler = api.rstrip("/"), carbon.rstrip("/"), scaler.rstrip("/")
        self.http = http or httpx.Client(timeout=HTTP_TIMEOUT_S)
        self.scaler_headers = {"X-Scaler-Token": scaler_token} if scaler_token else {}
        self.requests = Counter()

    # -------------------------------------------------------------- API (counted)
    def api_call(self, method: str, path: str, key: str, timeout_s: float = HTTP_TIMEOUT_S) -> httpx.Response | None:
        try:
            resp = self.http.request(method, f"{self.api}{path}", headers={"X-API-Key": key}, timeout=timeout_s)
        except httpx.HTTPError:
            self.requests.add(False)
            return None
        self.requests.add(resp.status_code < 500)
        return resp

    def audit(self, key: str) -> dict:
        """POST /audits until the audit comes back (202 "running" -> ask again after Retry-After)."""
        deadline = time.monotonic() + AUDIT_TIMEOUT_S
        while time.monotonic() < deadline:
            resp = self.api_call("POST", "/audits", key, timeout_s=AUDIT_TIMEOUT_S)
            if resp is None:
                continue
            body = resp.json()
            if resp.status_code == 202 and body.get("status") == "running":
                time.sleep(float(resp.headers.get("Retry-After", 30)))
                continue
            resp.raise_for_status()
            return body
        raise TimeoutError(f"no audit after {AUDIT_TIMEOUT_S} s")

    # -------------------------------------------------------------- carbon, scaler
    def simulate(self, intensity: float, zone: str | None = None) -> None:
        body = {"intensity": intensity} | ({"zone": zone} if zone else {})
        self.http.post(f"{self.carbon}/carbon/simulate", json=body).raise_for_status()

    def carbon_status(self) -> dict:
        return self.http.get(f"{self.carbon}/carbon/status").json()

    def large_model(self) -> dict:
        resp = self.http.get(f"{self.scaler}/scale/{LARGE_MODEL}", headers=self.scaler_headers)
        resp.raise_for_status()
        return resp.json()


# ------------------------------------------------------------------ tests
def t1_saved(cluster: Cluster, key: str, levels=tuple(LEVEL_INTENSITY)) -> list[Row]:
    """S2: a stored audit (and its report, if it has one) comes back fast in every level."""
    audit_id = cluster.audit(key)["audit_id"]
    rows = []
    for level in levels:
        cluster.simulate(LEVEL_INTENSITY[level])
        times = []
        for i in range(SAVED_REQUESTS):
            path = f"/audits/{audit_id}" + ("/report" if i % 2 else "")
            start = time.monotonic()
            cluster.api_call("GET", path, key)
            times.append(time.monotonic() - start)
        value = p95(times)
        rows.append(
            Row("T1 S2 saved report p95", level, f"{value:.2f} s", f"< {SAVED_P95_S:.0f} s", value < SAVED_P95_S)
        )
    return rows


def t2_t3_new(cluster: Cluster, specs: list[dict]) -> list[Row]:
    """S3 and S5: one new audit per level; its duration, and its F1 if the catalogue has a ground truth."""
    from fairtag.ingestion import read_ground_truth  # only needed for T3, and only in the project's venv

    rows = []
    for spec in specs:
        level = spec["level"]
        cluster.simulate(LEVEL_INTENSITY[level])
        start = time.monotonic()
        audit = cluster.audit(spec["key"])
        took = time.monotonic() - start
        rows.append(Row("T2 S3 new score p95", level, f"{took:.0f} s", "< 2 min", took < NEW_P95_S))
        if spec.get("truth"):
            value = f1(audit_pairs(audit), set(read_ground_truth(spec["truth"])))
            target = F1_TARGET[level]
            rows.append(Row("T3 S5 matching F1", level, f"{value:.2f}", f">= {target:.2f}", value >= target))
    return rows


def t5_red(cluster: Cluster, limit_s: float = RECONFIG_S, clock=time.monotonic, sleep=time.sleep) -> Row:
    """S6: from GREEN to RED; done when the level is RED and llm-large is at 0 replicas."""
    cluster.simulate(START_INTENSITY)
    cluster.simulate(LEVEL_INTENSITY["RED"])

    def switched_off() -> bool:
        state = cluster.large_model()
        return cluster.carbon_status()["level"] == "RED" and state["replicas"] == 0 and state["ready_replicas"] == 0

    took = wait_until(switched_off, limit_s, clock, sleep)
    result = "not within the limit" if took is None else f"{took / 60:.1f} min"
    return Row("T5 S6 reaction to RED", "-", result, "<= 15 min", took is not None)


def t6_zone(
    cluster: Cluster, zones: list[str], limit_s: float = RECONFIG_S, clock=time.monotonic, sleep=time.sleep
) -> Row:
    """S6: another zone becomes 100 better; done when llm-large runs there and the rollout is complete."""
    current = cluster.carbon_status()["zone"]
    target = next(z for z in zones if z != current)
    base = LEVEL_INTENSITY["AMBER"]
    for zone in zones:
        cluster.simulate(base - ZONE_ADVANTAGE if zone == target else base, zone)

    def moved() -> bool:
        state = cluster.large_model()
        return state.get("zone") == target and state.get("rollout_complete", True)

    took = wait_until(moved, limit_s, clock, sleep)
    result = "not within the limit" if took is None else f"{took / 60:.1f} min ({current} -> {target})"
    return Row("T6 S6 zone switch", "-", result, "<= 15 min", took is not None)


class Probe:
    """T6b: one API request every 2 s in the background, while T5 and T6 run."""

    def __init__(self, cluster: Cluster, key: str, path: str):
        self.cluster, self.key, self.path = cluster, key, path
        self.counter = Counter()
        self._stop = threading.Event()
        self._thread = threading.Thread(target=self._run, daemon=True)

    def _run(self) -> None:
        while not self._stop.is_set():
            resp = self.cluster.api_call("GET", self.path, self.key)
            self.counter.add(resp is not None and resp.status_code < 500)
            self._stop.wait(PROBE_EVERY_S)

    def __enter__(self) -> "Probe":
        self._thread.start()
        return self

    def __exit__(self, *exc) -> None:
        self._stop.set()
        self._thread.join()

    def row(self) -> Row:
        share = self.counter.share
        total = self.counter.ok + self.counter.failed
        return Row("T6b S1 during the switch", "-", f"{share:.1%} of {total}", ">= 99 %", share >= AVAILABILITY)


def availability_row(cluster: Cluster) -> Row:
    share = cluster.requests.share
    total = cluster.requests.ok + cluster.requests.failed
    return Row("T4 S1 availability", "all", f"{share:.1%} of {total}", ">= 99 %", share >= AVAILABILITY)


# ------------------------------------------------------------------ output, CLI
def markdown(rows: list[Row]) -> str:
    """The rows in the format of the results table in slo-test-report.md."""
    lines = ["| Test | Level | Result | Target | OK |", "|---|---|---|---|---|"]
    lines += [f"| {r.test} | {r.level} | {r.result} | {r.target} | {'yes' if r.ok else 'no'} |" for r in rows]
    return "\n".join(lines)


def parse_audit_spec(text: str) -> dict:
    """'GREEN,KEY,truth=data/synthetic/pinkprice' -> {'level': 'GREEN', 'key': 'KEY', 'truth': '...'}."""
    level, key, *rest = text.split(",")
    if level.upper() not in LEVEL_INTENSITY or not key:
        raise argparse.ArgumentTypeError(f"--audit must be LEVEL,KEY[,truth=DIR] with LEVEL in {list(LEVEL_INTENSITY)}")
    spec = {"level": level.upper(), "key": key}
    for item in rest:
        name, _, value = item.partition("=")
        if name != "truth" or not Path(value).is_dir():
            raise argparse.ArgumentTypeError(f"unknown option or missing folder in --audit: {item!r}")
        spec["truth"] = value
    return spec


def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--api", default="http://localhost:8000")
    parser.add_argument("--carbon", default="http://localhost:8001")
    parser.add_argument("--scaler", default="http://localhost:8002")
    parser.add_argument("--scaler-token", default="")
    parser.add_argument(
        "--report-key", required=True, help="API key of a brand that already has a stored audit (T1, T6b)"
    )
    parser.add_argument(
        "--audit", type=parse_audit_spec, action="append", default=[], help="LEVEL,KEY[,truth=DIR] (T2, T3)"
    )
    parser.add_argument("--zones", default="", help="comma-separated zones for T6, e.g. AT,NO; empty = skip T6")
    parser.add_argument("--out", default="", help="also write the rows as JSON to this file")
    return parser.parse_args(argv)


def run(args: argparse.Namespace, cluster: Cluster) -> list[Row]:
    rows = t1_saved(cluster, args.report_key)
    rows += t2_t3_new(cluster, args.audit)
    audit_id = cluster.audit(args.report_key)["audit_id"]
    with Probe(cluster, args.report_key, f"/audits/{audit_id}") as probe:
        rows.append(t5_red(cluster))
        zones = [z for z in args.zones.split(",") if z]
        if len(zones) > 1:
            rows.append(t6_zone(cluster, zones))
    rows.append(probe.row())
    rows.append(availability_row(cluster))
    return rows


def main(argv: list[str] | None = None, cluster: Cluster | None = None) -> int:
    args = parse_args(argv)
    cluster = cluster or Cluster(args.api, args.carbon, args.scaler, args.scaler_token)
    rows = run(args, cluster)
    print(markdown(rows))
    if args.out:
        Path(args.out).write_text(json.dumps([asdict(r) for r in rows], indent=2) + "\n")
    return 0 if all(r.ok for r in rows) else 1


if __name__ == "__main__":  # pragma: no cover
    sys.exit(main())
