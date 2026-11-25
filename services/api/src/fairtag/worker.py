"""Report worker: entrypoint for the Kubernetes CronJob (UC2 / F6).

Same image as the API, different command: `python -m fairtag.worker`.
It asks the Carbon Controller whether queued work may run now; if yes it
processes PENDING reports (the processing itself is implemented by the
backend team in `process_pending_reports`).
"""

import logging
import sys

import httpx

from fairtag.config import Settings, get_settings

log = logging.getLogger("fairtag.worker")


def queue_allowed(settings: Settings, client: httpx.Client | None = None) -> bool:
    """Ask the Carbon Controller `GET /carbon/queue-allowed`.

    If the controller cannot be reached we do NOT process the queue: this
    matches the fail-open rule in carbon-design.md (unknown signal = AMBER,
    and AMBER keeps full reports queued).
    """
    client = client or httpx.Client(timeout=settings.http_timeout_s)
    try:
        resp = client.get(f"{settings.carbon_url}/carbon/queue-allowed")
        resp.raise_for_status()
        data = resp.json()
    except (httpx.HTTPError, ValueError) as exc:
        log.warning("carbon controller unreachable (%s); treating as AMBER, queue stays", exc)
        return False
    log.info("carbon controller says allowed=%s reason=%s", data.get("allowed"), data.get("reason"))
    return bool(data.get("allowed"))


def process_pending_reports(settings: Settings) -> int:
    """Placeholder: backend team implements loading PENDING analyses from the DB
    and generating the full report. Returns the number of reports processed."""
    log.info("no report processor implemented yet; nothing processed")
    return 0


def main(settings: Settings | None = None, client: httpx.Client | None = None) -> int:
    settings = settings or get_settings()
    if not queue_allowed(settings, client):
        log.info("grid not clean enough; leaving reports PENDING")
        return 0
    processed = process_pending_reports(settings)
    log.info("processed %d pending report(s)", processed)
    return 0


if __name__ == "__main__":  # pragma: no cover
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s %(message)s")
    sys.exit(main())
