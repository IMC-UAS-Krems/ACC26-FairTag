"""Send the CodeCarbon result of a CI run to the Pushgateway, so Grafana shows it (owner: Lucía, ADR-013, ADR-019).

A CI run is a batch job: it ends before Prometheus could scrape it. So CI pushes
its last measurement to the Pushgateway in the cluster, and Prometheus scrapes
the Pushgateway like any other target:

    1. read      the last row of CodeCarbon's emissions.csv (written by measure_emissions.py)
    2. convert   kg -> g and kWh -> Wh, the units of our own estimate (fairtag.energy)
    3. push      PUT <url>/metrics/job/<project>: replaces the previous run's values

    python scripts/push_emissions.py emissions/emissions.csv --url "$FAIRTAG_PUSHGATEWAY_URL"

Conventions:
  - These are CodeCarbon values (measured, or CodeCarbon's own CPU estimate), kept
    apart from the services' estimate (fairtag_co2_grams_total, "estimated").
  - Never fails CI: a run on GitHub's machines has no cluster to push to, so a
    failed push only prints a warning and returns 0.
"""

import argparse
import csv
import sys
import urllib.error
import urllib.request
from collections.abc import Callable
from pathlib import Path

GRAMS_PER_KG = 1000
WH_PER_KWH = 1000
TIMEOUT_S = 10.0

# metric name -> (CSV column, factor, help text)
METRICS = {
    "fairtag_ci_co2_grams": ("emissions", GRAMS_PER_KG, "CO2 of the last CI test run (CodeCarbon)"),
    "fairtag_ci_energy_wh": ("energy_consumed", WH_PER_KWH, "Energy of the last CI test run (CodeCarbon)"),
    "fairtag_ci_duration_seconds": ("duration", 1, "Duration of the last CI test run"),
}


class EmissionsError(ValueError):
    """The emissions file cannot be read."""


def last_run(path: Path) -> dict[str, str]:
    """The last row of CodeCarbon's CSV (one row is appended per run)."""
    try:
        with path.open(newline="", encoding="utf-8") as f:
            rows = list(csv.DictReader(f))
    except OSError as exc:
        raise EmissionsError(f"cannot read {str(path)!r}: {exc}") from exc
    if not rows:
        raise EmissionsError(f"{str(path)!r} has no measurement")
    return rows[-1]


def to_text(row: dict[str, str]) -> str:
    """Prometheus text format for the three gauges of one run."""
    lines = []
    for name, (column, factor, help_text) in METRICS.items():
        try:
            value = float(row[column]) * factor
        except (KeyError, ValueError) as exc:
            raise EmissionsError(f"column {column!r} is missing or not a number: {row.get(column)!r}") from exc
        lines += [f"# HELP {name} {help_text}", f"# TYPE {name} gauge", f"{name} {value}"]
    return "\n".join(lines) + "\n"


def push(url: str, project: str, text: str, timeout: float = TIMEOUT_S) -> None:
    req = urllib.request.Request(
        f"{url.rstrip('/')}/metrics/job/{project}", data=text.encode(), method="PUT"
    )  # fmt: skip
    with urllib.request.urlopen(req, timeout=timeout):
        pass


def main(argv: list[str] | None = None, send: Callable[[str, str, str], None] = push) -> int:
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("csv", type=Path, help="emissions.csv written by measure_emissions.py")
    p.add_argument("--url", required=True, help="Pushgateway base URL")
    p.add_argument("--project", default="ci-tests", help="job label in Prometheus")
    args = p.parse_args(argv)
    try:
        text = to_text(last_run(args.csv))
        send(args.url, args.project, text)
    except (EmissionsError, urllib.error.URLError, OSError) as exc:
        print(f"warning: CI footprint not pushed to Grafana: {exc}")
        return 0
    print(f"pushed CI footprint of job {args.project!r} to {args.url}")
    return 0


if __name__ == "__main__":  # pragma: no cover
    sys.exit(main())
