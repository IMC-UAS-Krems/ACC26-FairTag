"""One log format for the API and the report worker, with a request id on every line (owner: Lucía).

Why: `kubectl logs -f` must show what happens at every moment of the demo,
and one id must tie together all lines of one request (session 7, "logs and
distributed tracing"):

    ... 12:00:01,204 INFO  fairtag.api           [a1b2c3d4e5f6] POST /audits started
    ... 12:00:01,310 INFO  fairtag.orchestrator  [a1b2c3d4e5f6] audit of brand 'pinkprice': 412 products,
                                                                catalogue v3, tier small, carbon intensity 412 gCO2/kWh
    ... 12:00:09,418 INFO  fairtag.api           [a1b2c3d4e5f6] POST /audits 202 in 8.2 s (brand 'pinkprice')

Conventions:
  - The id comes from the caller's X-Request-ID header, or a new one is made;
    the API sends it back in the same header, so a user can quote it.
  - Lines outside a request (startup, the CronJob) show "[-]".
  - A context variable carries the id, so the orchestrator logs it without
    knowing about HTTP (FastAPI copies it into the worker threads).
"""

import logging
import uuid
from contextvars import ContextVar

LOG_FORMAT = "%(asctime)s %(levelname)-5s %(name)-21s [%(request_id)s] %(message)s"
NO_REQUEST = "-"  # lines that do not belong to a request
REQUEST_ID_LENGTH = 12  # short enough to read aloud, long enough to be unique in a demo
MAX_REQUEST_ID_LENGTH = 64  # a caller's id is cut, so a client cannot flood the logs

request_id: ContextVar[str] = ContextVar("request_id", default=NO_REQUEST)


class RequestIdFilter(logging.Filter):
    """Adds `request_id` to every record, so the format never fails on a missing field."""

    def filter(self, record: logging.LogRecord) -> bool:
        record.request_id = request_id.get()
        return True


def new_request_id(header: str | None) -> str:
    """The caller's X-Request-ID (cut to 64 characters), or a new random id."""
    header = (header or "").strip()
    return header[:MAX_REQUEST_ID_LENGTH] if header else uuid.uuid4().hex[:REQUEST_ID_LENGTH]


def setup_logging(level: int = logging.INFO) -> None:
    """INFO lines with the request id on stderr. Called once at startup (API import, worker main)."""
    handler = logging.StreamHandler()
    handler.setFormatter(logging.Formatter(LOG_FORMAT))
    handler.addFilter(RequestIdFilter())
    logging.basicConfig(level=level, handlers=[handler], force=True)  # force: replace a default handler
