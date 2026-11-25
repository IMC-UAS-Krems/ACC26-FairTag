"""Run a command and measure its energy use and CO2 with CodeCarbon.

Used in CI to report the footprint of every pipeline run (the test suite):

  python scripts/measure_emissions.py --project ci-tests --output emissions -- pytest --cov

Writes emissions/emissions.csv (uploaded as a workflow artifact) and returns
the command's exit code, so a failing test still fails the job.
Without a readable hardware power sensor (GitHub's machines, or a Mac without
admin rights) CodeCarbon estimates from the CPU model/TDP: good for comparing
runs, not an exact value.
"""

import argparse
import subprocess
import sys
from pathlib import Path


def main(argv: list[str] | None = None, run=subprocess.run) -> int:
    p = argparse.ArgumentParser()
    p.add_argument("--project", default="fairtag-ci")
    p.add_argument("--output", default="emissions")
    p.add_argument("--country", default="AUT", help="ISO code for the grid carbon intensity (Austria)")
    p.add_argument("cmd", nargs=argparse.REMAINDER)
    args = p.parse_args(argv)
    cmd = args.cmd[1:] if args.cmd[:1] == ["--"] else args.cmd
    if not cmd:
        p.error("no command given (use: -- <command> ...)")

    from codecarbon import OfflineEmissionsTracker

    Path(args.output).mkdir(parents=True, exist_ok=True)
    tracker = OfflineEmissionsTracker(
        project_name=args.project,
        country_iso_code=args.country,
        output_dir=args.output,
        log_level="warning",
    )
    tracker.start()
    try:
        code = run(cmd).returncode
    finally:
        kg = tracker.stop() or 0.0
    print(f"{args.project}: {kg * 1000:.3f} gCO2e (CodeCarbon estimate)")
    return code


if __name__ == "__main__":  # pragma: no cover
    sys.exit(main())
