"""Carbon-aware gate for the CD pipeline (owner: Lucía, ADR-012).

Asks the Carbon Controller for the current grid level and decides:

  level   deploy?   heavy jobs (AI evaluation with the large LLM)?
  GREEN   yes       yes
  AMBER   yes       no   (save energy, run them later)
  RED     no        no   (deploy deferred; the scheduled CD run retries)

`--force` (manual run for urgent fixes) allows everything.
If the controller cannot be reached the level is AMBER: the same fail-open rule
as docs/carbon/carbon-design.md (this also makes the very first deploy possible,
when no controller is running yet).

Writes level / deploy / heavy to $GITHUB_OUTPUT and a line to the job summary.
"""

import argparse
import json
import os
import sys
import urllib.error
import urllib.request
from collections.abc import Callable

TIMEOUT_S = 5.0  # a slow controller must not hold up the pipeline; no answer = AMBER
# level -> (deploy, heavy jobs)
DECISIONS = {
    "GREEN": (True, True),
    "AMBER": (True, False),
    "RED": (False, False),
}


def fetch_level(url: str, timeout: float = TIMEOUT_S) -> tuple[str, str]:
    """Returns (level, source)."""
    try:
        with urllib.request.urlopen(f"{url.rstrip('/')}/carbon/status", timeout=timeout) as resp:
            data = json.load(resp)
        level = str(data.get("level", "")).upper()
        if level in DECISIONS:
            return level, f"controller ({data.get('intensity')} gCO2/kWh, {data.get('source')})"
        return "AMBER", f"fail-open (unknown level {level!r})"
    except (urllib.error.URLError, TimeoutError, ValueError, OSError) as exc:
        return "AMBER", f"fail-open (controller unreachable: {exc})"


def decide(level: str, force: bool) -> tuple[bool, bool]:
    if force:
        return True, True
    return DECISIONS[level]


def _append(env_var: str, text: str) -> None:
    path = os.environ.get(env_var)
    if path:
        with open(path, "a", encoding="utf-8") as f:
            f.write(text)


def main(argv: list[str] | None = None, fetch: Callable[[str], tuple[str, str]] = fetch_level) -> int:
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--url", required=True, help="Carbon Controller base URL, e.g. http://192.168.49.2:30081")
    p.add_argument("--force", default="false", help="'true' to ignore the carbon level")
    args = p.parse_args(argv)

    force = args.force.lower() == "true"
    level, source = fetch(args.url)
    deploy, heavy = decide(level, force)

    print(f"carbon level {level} from {source}; deploy={deploy} heavy={heavy} force={force}")
    _append("GITHUB_OUTPUT", f"level={level}\ndeploy={str(deploy).lower()}\nheavy={str(heavy).lower()}\n")
    _append(
        "GITHUB_STEP_SUMMARY",
        f"### Carbon gate\n\nLevel **{level}** ({source}) -> deploy: **{deploy}**, "
        f"heavy jobs: **{heavy}**{' (forced)' if force else ''}\n",
    )
    return 0


if __name__ == "__main__":  # pragma: no cover
    sys.exit(main())
