"""Live demo of FairTag's carbon-aware behaviour (docs/carbon/carbon-design.md, "Demo").

Tells the story step by step and waits for Enter after each step:

  1. Start        - current carbon level, tier and llm-large replicas
  2. Dirty grid   - simulate 400 gCO2/kWh -> RED, small model, no reports, llm-large off
  3. Clean grid   - simulate 80 gCO2/kWh  -> GREEN, large model, reports allowed, llm-large on
  4. Zone switch  - only with --zones: AT 250, NO 80 -> llm-large moves to NO

  python scripts/carbon_demo.py                 # docker compose (localhost:8001 / :8002)
  python scripts/carbon_demo.py --zones         # minikube with zones (after scripts/open_ports.sh)
  python scripts/carbon_demo.py --no-pause      # run straight through, e.g. for a rehearsal

Only uses the Python standard library, so it runs without the project's venv.
"""

import argparse
import json
import os
import sys
import time
import urllib.error
import urllib.request
from collections.abc import Callable

LARGE_MODEL = "llm-large"
CARBON_HINT = (
    "Start it with 'docker compose up -d', or for minikube run 'scripts/open_ports.sh' in a second terminal. "
    "Use --carbon-url if it runs somewhere else."
)
SCALER_HINT = (
    "The demo goes on without the replica numbers. Start it with 'docker compose up -d', or for minikube run "
    "'scripts/open_ports.sh'. Use --scaler-url / --scaler-token if needed."
)
ZONES_HINT = (
    "The zone switch needs zones: deploy with zones.enabled=true (see scripts/minikube_zones.sh). "
    "docker compose has no zones, so run the demo there without --zones."
)


class ServiceError(Exception):
    """A service did not give a usable answer. `status` is the HTTP status (None = not reachable)."""

    def __init__(self, message: str, status: int | None = None) -> None:
        super().__init__(message)
        self.status = status


Request = Callable[..., dict]


def http_json(method: str, url: str, body: dict | None = None, headers: dict | None = None, timeout=5.0) -> dict:
    """One HTTP call that returns JSON; every failure becomes a ServiceError."""
    data = json.dumps(body).encode() if body is not None else None
    req = urllib.request.Request(url, data=data, method=method, headers={"Content-Type": "application/json"})
    for key, value in (headers or {}).items():
        req.add_header(key, value)
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            return json.load(resp)
    except urllib.error.HTTPError as exc:
        detail = exc.read().decode(errors="replace")[:200]
        raise ServiceError(f"{method} {url} answered {exc.code}: {detail}", exc.code) from exc
    except (urllib.error.URLError, TimeoutError, OSError) as exc:
        raise ServiceError(f"{url} is not reachable ({exc})") from exc
    except ValueError as exc:
        raise ServiceError(f"{url} did not answer with JSON ({exc})") from exc


class Demo:
    def __init__(
        self,
        carbon_url: str,
        scaler_url: str,
        scaler_token: str = "",
        pause: bool = True,
        zone_wait_s: float = 720,
        poll_s: float = 10,
        request: Request = http_json,
        out: Callable[[str], None] = print,
        ask: Callable[[str], str] = input,
        sleep: Callable[[float], None] = time.sleep,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        self.carbon_url = carbon_url.rstrip("/")
        self.scaler_url = scaler_url.rstrip("/")
        self.scaler_token = scaler_token
        self.pause = pause
        self.zone_wait_s = zone_wait_s
        self.poll_s = poll_s
        self.request, self.out, self.ask, self.sleep, self.clock = request, out, ask, sleep, clock
        self._scaler_warned = False

    # ------------------------------------------------------------ services
    def carbon(self, path: str, body: dict | None = None) -> dict:
        method = "POST" if body is not None else "GET"
        return self.request(method, f"{self.carbon_url}{path}", body)

    def simulate(self, intensity: float, zone: str | None = None) -> dict:
        """Set a value by hand. Without a zone the controller uses the zone llm-large is in now."""
        body: dict = {"intensity": intensity}
        if zone:
            body["zone"] = zone
        return self.carbon("/carbon/simulate", body)

    def llm_large(self) -> str:
        """Replicas (and zone) of llm-large from the Scaler, or 'not available'."""
        headers = {"X-Scaler-Token": self.scaler_token} if self.scaler_token else {}
        try:
            data = self.request("GET", f"{self.scaler_url}/scale/{LARGE_MODEL}", None, headers)
        except ServiceError as exc:
            if not self._scaler_warned:
                self._scaler_warned = True
                self.out(f"  (Scaler: {exc}. {SCALER_HINT})")
            return "not available"
        text = f"{data.get('replicas')} replica(s)"
        if data.get("ready_replicas") is not None:
            text += f", {data['ready_replicas']} ready"
        if data.get("zone"):
            text += f", zone {data['zone']}"
        return text

    # -------------------------------------------------------------- output
    def show_state(self) -> dict:
        status = self.carbon("/carbon/status")
        tier = self.carbon("/carbon/tier").get("tier")
        level = status.get("level")
        # Same rule as the Report CronJob (one GET /carbon/status per run): reports run only in GREEN.
        reports = "allowed" if level == "GREEN" else "not allowed, they wait in the queue"
        self.out(
            f"  level:         {level}  ({status.get('intensity')} gCO2/kWh, "
            f"zone {status.get('zone', '-')}, source {status.get('source')})"
        )
        self.out(f"  model tier:    {tier}")
        self.out(f"  reports now:   {reports} (level {level})")
        self.out(f"  {LARGE_MODEL}:     {self.llm_large()}")
        return status

    def step(self, number: int, title: str, sentence: str) -> None:
        self.out("")
        self.out(f"=== Step {number}: {title} ===")
        self.out(sentence)

    def wait_for_enter(self) -> None:
        if self.pause:
            self.ask("\n[Press Enter for the next step] ")

    # --------------------------------------------------------------- story
    def step_start(self) -> None:
        self.step(1, "Start", "FairTag asks the Carbon Controller how clean the electricity is right now.")
        self.show_state()

    def step_dirty(self) -> None:
        self.step(
            2,
            "Dirty grid",
            "The grid is dirty now (400 gCO2/kWh), so FairTag uses the small model, holds back reports "
            "and switches the large model off.",
        )
        self.simulate(400)
        self.show_state()

    def step_clean(self) -> None:
        self.step(
            3,
            "Clean grid",
            "Now there is lots of clean electricity (80 gCO2/kWh), so the large model is switched on again "
            "and waiting reports may run.",
        )
        self.simulate(80)
        self.show_state()

    def step_zone(self) -> bool:
        self.step(
            4,
            "Zone switch",
            "Austria's grid gets worse (250) while Norway is very clean (80). The controller moves the large model "
            "to Norway, but only after Norway is better at 2 checks in a row, because restarting the model also "
            "costs energy.",
        )
        try:
            self.simulate(250, "AT")
            self.simulate(80, "NO")
        except ServiceError as exc:
            if exc.status == 422:
                self.out(f"  Zones are not enabled: {exc}\n  {ZONES_HINT}")
                return False
            raise
        deadline = self.clock() + self.zone_wait_s
        status = self.carbon("/carbon/status")
        while status.get("zone") != "NO":
            left = deadline - self.clock()
            if left <= 0:
                self.out(
                    f"  Still in zone {status.get('zone')} after {self.zone_wait_s:.0f} s. The controller checks only "
                    "every CARBON_POLL_INTERVAL_S seconds (default 300); for the demo set it to 30."
                )
                return False
            self.out(f"  waiting for the controller's checks ... still in {status.get('zone')} ({left:.0f} s left)")
            self.sleep(min(self.poll_s, left))
            status = self.carbon("/carbon/status")
        # The level comes from NO right away: its 80 was set by hand, so it counts as confirmed.
        self.out("  Moved to NO: the large model now runs where the electricity is cleanest.")
        self.show_state()
        return True

    def run(self, zones: bool = False) -> int:
        steps = [self.step_start, self.step_dirty, self.step_clean]
        try:
            for i, step in enumerate(steps):
                step()
                if i < len(steps) - 1 or zones:
                    self.wait_for_enter()
            if zones and not self.step_zone():
                return 1
        except ServiceError as exc:
            self.out(f"\nThe Carbon Controller did not answer: {exc}\n{CARBON_HINT}")
            return 1
        except (KeyboardInterrupt, EOFError):
            self.out("\nDemo stopped.")
            return 1
        self.out("\nDemo finished.")
        return 0


def main(argv: list[str] | None = None, request: Request = http_json) -> int:
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    env = os.environ.get
    p.add_argument("--carbon-url", default=env("CARBON_URL", "http://localhost:8001"), help="Carbon Controller")
    p.add_argument("--scaler-url", default=env("SCALER_URL", "http://localhost:8002"), help="Scaler")
    p.add_argument(
        "--scaler-token", default=env("SCALER_TOKEN", "dev-token"), help="X-Scaler-Token (compose: dev-token)"
    )
    p.add_argument("--no-pause", action="store_true", help="do not wait for Enter between the steps")
    p.add_argument("--zones", action="store_true", help="also show the zone switch (needs zones.enabled=true)")
    p.add_argument("--zone-wait", type=float, default=720, help="max. seconds to wait for the zone switch")
    args = p.parse_args(argv)

    demo = Demo(
        args.carbon_url,
        args.scaler_url,
        args.scaler_token,
        pause=not args.no_pause,
        zone_wait_s=args.zone_wait,
        request=request,
    )
    return demo.run(zones=args.zones)


if __name__ == "__main__":  # pragma: no cover
    sys.exit(main())
