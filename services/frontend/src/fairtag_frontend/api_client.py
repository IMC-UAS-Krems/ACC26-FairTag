"""The frontend's only way to the backend: the FairTag API and the Carbon Controller (owner: Jessica, ADR-020).

Routes (docs/api/api-spec.md, Lucía):

    GET  /brands               the brand of the API key and its catalogue
    POST /audits               start an audit: 200 complete or failed, 202 report pending,
                               202 {"status": "running"} while the same audit is still matching
    GET  /audits               past audits of the brand, newest first (from the cache)
    GET  /audits/{id}          one stored audit, without the full report
    GET  /audits/{id}/report   200 full report, 202 still pending, 409 failed 3 times
    GET  /carbon/status        Carbon Controller: level, intensity, zone (no key needed)

Design notes:
- Two classes with the same methods: FairTagClient (HTTP) and DemoClient (local
  file, no API needed). The page only calls these methods, so a change in the
  API routes is a change in this file only.
- The API key is typed in by the user and kept in memory only. It is sent as the
  X-API-Key header; the API takes the brand from the key, never from the request.
- Every call has a timeout. Starting an audit gets a longer one (AUDIT_TIMEOUT_S):
  POST /audits runs the whole matching synchronously. If it still times out, the
  audit keeps running on the server, so the timeout counts as "running", not as an
  error (the page asks again). Carbon Controller not reachable -> AMBER (the agreed
  fail-open rule, docs/carbon/carbon-design.md).
- Answers are checked before use: a missing field raises ApiError, it is never guessed.
"""

import json
import os
import sys
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, replace
from datetime import UTC, datetime
from pathlib import Path

import httpx

TIMEOUT_S = 10.0  # reading data or a report: longer than this means something is wrong
AUDIT_TIMEOUT_S = 300.0  # POST /audits matches the whole catalogue with an LLM before it answers
DEFAULT_API_URL = "http://localhost:8000"  # docker-compose ports; Helm sets the env variables
DEFAULT_CARBON_URL = "http://localhost:8001"
LEVELS = ("GREEN", "AMBER", "RED")
FAIL_OPEN_LEVEL = "AMBER"  # Carbon Controller down -> AMBER (carbon-design.md)
UNREACHABLE = "unreachable"  # `source` of the status when the Carbon Controller did not answer
COMPLETE, PENDING, FAILED = "complete", "report_pending", "failed"  # AuditStatus values in fairtag.domain
RUNNING = "running"  # POST /audits while the same catalogue is still being matched: never stored
RETRY_AFTER_S = 30  # the API's Retry-After for "running" (api.py RETRY_AFTER_S)
NOT_BUILT_YET = ("/brands", "/audits")  # spec routes without a 404 answer: 404 means the API lacks them

DEMO_AUDIT_FILE = Path(__file__).with_name("demo_audit.json")  # built by scripts/build_demo_report.py
DEMO_INTENSITY = {"GREEN": 120.0, "AMBER": 210.0, "RED": 350.0}  # gCO2/kWh, inside each level's range
DEMO_ZONE = "demo"
DEMO_BRAND_NAME, DEMO_PRODUCT_COUNT = "Demo Basics", 10  # the sample audit's brand: 5 pairs = 10 products


class FrontendError(Exception):
    """The backend could not give the page what it asked for."""


class AuthError(FrontendError):
    """The API key is missing or unknown (401)."""


class NotAvailable(FrontendError):
    """The API does not have this route yet (it is in the spec, but not built)."""


class AuditRunning(FrontendError):
    """An audit of the same catalogue is still being matched (202 "running"); ask again after `retry_after_s`."""

    def __init__(self, detail: str, retry_after_s: int = RETRY_AFTER_S):
        super().__init__(detail)
        self.retry_after_s = retry_after_s


class ApiError(FrontendError):
    """The API is not reachable, answered with an error, or sent an answer without the agreed fields."""


class ApiTimeout(ApiError):
    """The API did not answer within the timeout (it may still be working on the request)."""


# ------------------------------------------------------------------ data
@dataclass(frozen=True)
class CarbonStatus:
    level: str
    intensity: float | None  # gCO2/kWh; None before the first reading or when not reachable
    zone: str | None
    source: str


@dataclass(frozen=True)
class Brand:
    brand_id: str
    name: str
    product_count: int


@dataclass(frozen=True)
class PastAudit:
    audit_id: str
    created_at: str
    status: str
    score: float
    model_tier: str


@dataclass(frozen=True)
class Audit:
    audit_id: str
    status: str  # COMPLETE, PENDING or FAILED
    result: dict  # CatalogueScore.to_dict(): score, categories, pairs
    report: dict | None = None  # the report generator's JSON, once it is ready
    waiting_s: int | None = None  # how long a pending report has waited


def _require(data: object, names: Sequence[str], what: str) -> None:
    missing = [n for n in names if n not in data] if isinstance(data, dict) else list(names)
    if missing:
        raise ApiError(f"the answer for {what} is missing the fields {missing!r}")


def _list_of(data: object, what: str) -> list:
    if not isinstance(data, list):
        raise ApiError(f"the answer for {what} is not a list: {data!r}")
    return data


def parse_audit(data: object) -> Audit:
    """Audit JSON as in docs/data-ai/sample_audit.json, plus the optional `report` field."""
    _require(data, ("audit_id", "status", "result"), "the audit")
    _require(data["result"], ("score", "categories", "pairs"), "the audit result")
    return Audit(data["audit_id"], data["status"], data["result"], data.get("report"))


# ------------------------------------------------------------------ real API
class FairTagClient:
    """Talks to the FairTag API (with the key) and the Carbon Controller (without)."""

    demo = False

    def __init__(
        self,
        api_url: str,
        carbon_url: str,
        api_key: str,
        client: httpx.Client | None = None,
        audit_timeout_s: float = AUDIT_TIMEOUT_S,
    ):
        self.api_url = api_url.rstrip("/")
        self.carbon_url = carbon_url.rstrip("/")
        self.http = client or httpx.Client()
        self.audit_timeout_s = audit_timeout_s
        self._headers = {"X-API-Key": api_key}
        self._retry_after_s = RETRY_AFTER_S  # Retry-After of the last answer

    def brands(self) -> list[Brand]:
        rows = _list_of(self._call("GET", "/brands")[1], "brands")
        for row in rows:
            _require(row, ("brand_id", "name", "product_count"), "a brand")
        return [Brand(r["brand_id"], r["name"], r["product_count"]) for r in rows]

    def start_audit(self) -> Audit:
        """Raises AuditRunning while the same audit is still matching, also when this request timed out:
        the server keeps matching, and the next POST /audits gets the result from the cache."""
        try:
            status, body = self._call("POST", "/audits", timeout_s=self.audit_timeout_s)
        except ApiTimeout as exc:
            raise AuditRunning(f"no answer after {self.audit_timeout_s:.0f} s, the audit is still running") from exc
        if status == 202 and isinstance(body, dict) and body.get("status") == RUNNING:
            raise AuditRunning(body.get("detail", "the audit is still running"), self._retry_after_s)
        return parse_audit(body)

    def check_report(self, audit: Audit) -> Audit:
        """The same audit with the full report, with how long the report has waited, or FAILED (409)."""
        status, body = self._call("GET", f"/audits/{audit.audit_id}/report", ok_codes=(409,))
        if status == 409:  # the report CronJob gave up after 3 tries; the score stays valid
            return replace(audit, status=FAILED, report=None, waiting_s=None)
        if status == 200:
            _require(body, ("report",), "the report")
            return replace(audit, status=COMPLETE, report=body["report"], waiting_s=None)
        return replace(audit, status=PENDING, waiting_s=body.get("waiting_s"))

    def open_audit(self, audit_id: str) -> Audit:
        """A stored audit (e.g. from the past audits list), with its report if there is one."""
        return self.check_report(parse_audit(self._call("GET", f"/audits/{audit_id}")[1]))

    def past_audits(self) -> list[PastAudit]:
        rows = _list_of(self._call("GET", "/audits")[1], "past audits")
        fields = ("audit_id", "created_at", "status", "score", "model_tier")
        for row in rows:
            _require(row, fields, "a past audit")
        return [PastAudit(*(r[f] for f in fields)) for r in rows]

    def carbon_status(self) -> CarbonStatus:
        try:
            resp = self.http.get(f"{self.carbon_url}/carbon/status", timeout=TIMEOUT_S)
            resp.raise_for_status()
            body = resp.json()
            if body["level"] not in LEVELS:
                raise ValueError(f"unknown level {body['level']!r}")
            return CarbonStatus(body["level"], body.get("intensity"), body.get("zone"), body.get("source", ""))
        except (httpx.HTTPError, ValueError, KeyError, TypeError):
            return CarbonStatus(FAIL_OPEN_LEVEL, None, None, UNREACHABLE)

    def _call(
        self, method: str, path: str, timeout_s: float = TIMEOUT_S, ok_codes: tuple[int, ...] = ()
    ) -> tuple[int, object]:
        """(status code, JSON body) of one API call; errors become the exceptions above,
        except the codes in `ok_codes`, which the caller handles itself."""
        try:
            resp = self.http.request(method, f"{self.api_url}{path}", headers=self._headers, timeout=timeout_s)
            body = resp.json()
        except httpx.TimeoutException as exc:
            raise ApiTimeout(f"{method} {path}: no answer from {self.api_url} after {timeout_s:.0f} s") from exc
        except httpx.HTTPError as exc:
            raise ApiError(f"API not reachable at {self.api_url}: {exc}") from exc
        except json.JSONDecodeError as exc:
            raise ApiError(f"{method} {path} did not answer with JSON (status {resp.status_code})") from exc
        self._retry_after_s = _retry_after(resp)
        if resp.status_code == 401:
            raise AuthError("missing or unknown API key")
        if resp.status_code == 404 and method == "GET" and path in NOT_BUILT_YET:
            raise NotAvailable(f"{method} {path}")
        if resp.status_code >= 400 and resp.status_code not in ok_codes:
            detail = body.get("detail", body) if isinstance(body, dict) else body
            raise ApiError(f"{method} {path} failed ({resp.status_code}): {detail}")
        return resp.status_code, body


def _retry_after(resp: httpx.Response) -> int:
    """Seconds from the Retry-After header; RETRY_AFTER_S if it is missing or not a number."""
    try:
        return int(resp.headers.get("Retry-After", RETRY_AFTER_S))
    except ValueError:
        return RETRY_AFTER_S


# ------------------------------------------------------------------ demo mode
class DemoClient:
    """Same methods as FairTagClient, from the sample audit and its prebuilt report. The grid level is set by hand."""

    demo = True

    def __init__(self, audit_file: Path = DEMO_AUDIT_FILE):
        self.sample = json.loads(audit_file.read_text())
        self.level = FAIL_OPEN_LEVEL
        self._audits: list[Audit] = []  # newest first
        self._created: dict[str, str] = {}

    def set_level(self, level: str) -> None:
        if level not in LEVELS:
            raise ValueError(f"level must be one of {LEVELS}, got {level!r}")
        self.level = level

    def brands(self) -> list[Brand]:
        return [Brand(self.sample["brand_id"], DEMO_BRAND_NAME, DEMO_PRODUCT_COUNT)]

    def start_audit(self) -> Audit:
        audit = replace(parse_audit(self.sample), audit_id=f"demo-{len(self._audits) + 1}")
        audit = self._with_report_if_green(audit)
        self._audits.insert(0, audit)
        self._created[audit.audit_id] = datetime.now(UTC).isoformat(timespec="seconds")
        return audit

    def check_report(self, audit: Audit) -> Audit:
        audit = self._with_report_if_green(audit)
        self._audits = [audit if a.audit_id == audit.audit_id else a for a in self._audits]
        return audit

    def open_audit(self, audit_id: str) -> Audit:
        audit = next((a for a in self._audits if a.audit_id == audit_id), None)
        if audit is None:
            raise ApiError(f"GET /audits/{audit_id} failed (404): audit not found")
        return self.check_report(audit)

    def past_audits(self) -> list[PastAudit]:
        return [
            PastAudit(a.audit_id, self._created[a.audit_id], a.status, a.result["score"], self.sample["model_tier"])
            for a in self._audits
        ]

    def carbon_status(self) -> CarbonStatus:
        return CarbonStatus(self.level, DEMO_INTENSITY[self.level], DEMO_ZONE, "demo")

    def _with_report_if_green(self, audit: Audit) -> Audit:
        """Green grid: the report is generated right away, like the report CronJob would do."""
        if self.level == "GREEN":
            return replace(audit, status=COMPLETE, report=self.sample["report"])
        return replace(audit, status=PENDING, report=None)


# ------------------------------------------------------------------ composition root
def build_client(
    api_key: str, argv: Sequence[str] | None = None, env: Mapping[str, str] | None = None
) -> FairTagClient | DemoClient:
    """DemoClient with `--demo` or FRONTEND_DEMO=1, else FairTagClient with the URLs and the audit
    timeout (FRONTEND_AUDIT_TIMEOUT_S, seconds) from the environment."""
    argv = sys.argv[1:] if argv is None else argv
    env = os.environ if env is None else env
    if "--demo" in argv or env.get("FRONTEND_DEMO") == "1":
        return DemoClient()
    return FairTagClient(
        env.get("FAIRTAG_API_URL", DEFAULT_API_URL),
        env.get("CARBON_URL", DEFAULT_CARBON_URL),
        api_key,
        audit_timeout_s=float(env.get("FRONTEND_AUDIT_TIMEOUT_S", AUDIT_TIMEOUT_S)),
    )
