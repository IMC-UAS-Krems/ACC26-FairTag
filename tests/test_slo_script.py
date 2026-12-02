"""Tests for scripts/slo_test.py with a fake cluster (no network): the SLO test must measure correctly."""

import json

import httpx
import pytest
import slo_test
from slo_test import Cluster, Counter, Probe, Row, audit_pairs, f1, markdown, p95, parse_audit_spec, wait_until

AUDIT = {
    "audit_id": "a1",
    "status": "complete",
    "result": {
        "pairs": [
            {"women_product_id": "W1", "men_product_id": "M1"},
            {"women_product_id": "W2", "men_product_id": "M9"},
        ]
    },
}


class FakeCluster:
    """API, Carbon Controller and Scaler in one MockTransport handler.

    The level follows the last simulated value right away; llm-large is at 0 after RED once `off_after`
    status checks have passed, and moves to the greener zone after `move_after` checks.
    """

    def __init__(self, running: int = 0, fail_every: int = 0, off_after: int = 1, move_after: int = 1):
        self.running, self.fail_every = running, fail_every
        self.off_after, self.move_after = off_after, move_after
        self.level, self.zone, self.values = "AMBER", "AT", {}
        self.replicas, self.checks, self.api_calls, self.posts = 1, 0, 0, 0

    def _check(self) -> None:
        self.checks += 1
        if self.level == "RED" and self.checks >= self.off_after:
            self.replicas = 0
        best = min(self.values, key=self.values.get) if self.values else self.zone
        if best != self.zone and self.checks >= self.move_after:
            self.zone = best

    def handler(self, request: httpx.Request) -> httpx.Response:
        path = request.url.path
        if request.url.host == "api":
            self.api_calls += 1
            if self.fail_every and self.api_calls % self.fail_every == 0:
                return httpx.Response(503, json={"detail": "down"})
            if path == "/audits" and request.method == "POST":
                self.posts += 1
                if self.posts <= self.running:
                    return httpx.Response(202, json={"status": "running"}, headers={"Retry-After": "0"})
                return httpx.Response(200, json=AUDIT)
            return httpx.Response(200, json={"audit_id": "a1"})
        if path == "/carbon/simulate":
            body = json.loads(request.content)
            zone = body.get("zone", self.zone)
            self.values[zone] = body["intensity"]
            if zone == self.zone:
                value = body["intensity"]
                self.level = "GREEN" if value < 150 else "RED" if value > 300 else "AMBER"
                self.checks = 0
            return httpx.Response(200, json={})
        if path == "/carbon/status":
            return httpx.Response(200, json={"level": self.level, "zone": self.zone})
        if path == "/scale/llm-large":
            assert request.headers["X-Scaler-Token"] == "tok"
            self._check()  # every poll of the test stands for time passing: the controller checks once
            return httpx.Response(
                200,
                json={
                    "replicas": self.replicas,
                    "ready_replicas": self.replicas,
                    "zone": self.zone,
                    "rollout_complete": True,
                },
            )
        raise AssertionError(path)


def cluster(fake: FakeCluster) -> Cluster:
    return Cluster(
        "http://api", "http://carbon", "http://scaler", "tok", httpx.Client(transport=httpx.MockTransport(fake.handler))
    )


class FakeClock:
    def __init__(self):
        self.now = 0.0

    def __call__(self) -> float:
        return self.now

    def sleep(self, seconds: float) -> None:
        self.now += seconds


# ---------------------------------------------------------------- helpers
def test_p95_is_the_nearest_rank():
    assert p95([float(i) for i in range(1, 101)]) == 95.0
    assert p95([3.0, 1.0]) == 3.0
    with pytest.raises(ValueError):
        p95([])


def test_f1_of_found_pairs():
    truth = {("W1", "M1"), ("W2", "M2")}
    assert f1(audit_pairs(AUDIT), truth) == pytest.approx(0.5)  # 1 of 2 found, 1 of 2 correct
    assert f1(set(), truth) == 0.0


def test_counter_share():
    counter = Counter()
    assert counter.share == 1.0
    for ok in (True, True, True, False):
        counter.add(ok)
    assert counter.share == 0.75


def test_wait_until_gives_the_time_or_none():
    clock = FakeClock()
    ticks = iter([False, False, True])
    assert wait_until(lambda: next(ticks), 60, clock, clock.sleep) == 2 * slo_test.POLL_S
    assert wait_until(lambda: False, 12, clock, clock.sleep) is None


def test_audit_spec_is_parsed_and_checked(tmp_path):
    assert parse_audit_spec(f"green,K,truth={tmp_path}") == {"level": "GREEN", "key": "K", "truth": str(tmp_path)}
    for bad in ("BLUE,K", "GREEN,", f"GREEN,K,foo={tmp_path}", "GREEN,K,truth=/no/such/dir"):
        with pytest.raises(Exception, match="--audit|unknown option"):
            parse_audit_spec(bad)


def test_markdown_rows_match_the_report_table():
    text = markdown([Row("T1 S2 saved report p95", "GREEN", "0.12 s", "< 2 s", True)])
    assert text.splitlines()[2] == "| T1 S2 saved report p95 | GREEN | 0.12 s | < 2 s | yes |"


# ---------------------------------------------------------------- cluster
def test_audit_asks_again_while_running():
    fake = FakeCluster(running=2)
    assert cluster(fake).audit("K")["audit_id"] == "a1"
    assert fake.posts == 3


def test_api_errors_count_against_availability():
    fake = FakeCluster(fail_every=2)
    c = cluster(fake)
    for _ in range(4):
        c.api_call("GET", "/audits/a1", "K")
    assert (c.requests.ok, c.requests.failed) == (2, 2)
    assert "50.0% of 4" in slo_test.availability_row(c).result


def test_unreachable_api_counts_as_failed():
    def down(request):
        raise httpx.ConnectError("refused")

    c = Cluster("http://api", "http://carbon", "http://scaler", "", httpx.Client(transport=httpx.MockTransport(down)))
    assert c.api_call("GET", "/health", "K") is None
    assert c.requests.failed == 1


# ---------------------------------------------------------------- tests T1-T6b
def test_t1_measures_every_level():
    rows = slo_test.t1_saved(cluster(FakeCluster()), "K")
    assert [r.level for r in rows] == ["GREEN", "AMBER", "RED"]
    assert all(r.ok for r in rows)


def test_t2_t3_time_and_f1_per_level(monkeypatch):
    monkeypatch.setattr("fairtag.ingestion.read_ground_truth", lambda folder: [("W1", "M1")])
    rows = slo_test.t2_t3_new(cluster(FakeCluster()), [{"level": "RED", "key": "K", "truth": "x"}])
    assert [r.test for r in rows] == ["T2 S3 new score p95", "T3 S5 matching F1"]
    assert rows[0].ok
    assert (rows[1].result, rows[1].ok) == ("0.67", False)  # 1 correct, 1 wrong -> below 0.90


def test_t5_waits_until_red_and_llm_large_off():
    clock = FakeClock()
    row = slo_test.t5_red(cluster(FakeCluster(off_after=3)), 600, clock, clock.sleep)
    assert row.ok and row.result == f"{2 * slo_test.POLL_S / 60:.1f} min"


def test_t5_fails_when_llm_large_stays_on():
    clock = FakeClock()
    row = slo_test.t5_red(cluster(FakeCluster(off_after=10_000)), 30, clock, clock.sleep)
    assert not row.ok and row.result == "not within the limit"


def test_t6_moves_to_the_greener_zone():
    clock = FakeClock()
    fake = FakeCluster(move_after=2)
    row = slo_test.t6_zone(cluster(fake), ["AT", "NO"], 600, clock, clock.sleep)
    assert row.ok and "AT -> NO" in row.result
    assert fake.values == {"AT": 210.0, "NO": 110.0}


def test_probe_counts_requests_in_the_background(monkeypatch):
    monkeypatch.setattr(slo_test, "PROBE_EVERY_S", 0.01)
    with Probe(cluster(FakeCluster()), "K", "/audits/a1") as probe:
        while probe.counter.ok < 3:
            pass
    assert probe.row().ok


def test_main_prints_the_table_writes_json_and_fails_on_a_missed_target(tmp_path, capsys, monkeypatch):
    monkeypatch.setattr(slo_test, "POLL_S", 0)
    out = tmp_path / "slo.json"
    code = slo_test.main(
        ["--report-key", "K", "--zones", "AT,NO", "--out", str(out)], cluster(FakeCluster(fail_every=7))
    )
    rows = json.loads(out.read_text())
    assert [r["test"] for r in rows][-4:] == [
        "T5 S6 reaction to RED",
        "T6 S6 zone switch",
        "T6b S1 during the switch",
        "T4 S1 availability",
    ]
    assert "| T4 S1 availability | all |" in capsys.readouterr().out
    assert code == 1  # every 7th API request fails -> availability below 99 %
