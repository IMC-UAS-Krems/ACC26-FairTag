"""Live demo of FairTag's carbon-aware behaviour (owner: Jessica, ADR-017/018).

Tells the story of docs/carbon/carbon-design.md ("Demo") step by step and waits for Enter after each step:

  1. Start        - current carbon level, tier and llm-large replicas
  2. Dirty grid   - simulate 400 gCO2/kWh -> RED, small model, no reports, llm-large off
  3. Clean grid   - simulate 80 gCO2/kWh  -> GREEN, large model, reports allowed, llm-large on
  4. Zone switch  - only with --zones: the other zones 250, NO 80 -> llm-large moves to NO

With --zones, steps 2 and 3 set the value for every zone. Otherwise a zone that keeps its start value
(e.g. NO at 200 while AT is at 400) is "better", and llm-large would move before step 4.

  python scripts/carbon_demo.py --scaler-token dev-token   # docker compose (localhost:8001 / :8002)
  python scripts/carbon_demo.py --zones                    # minikube with zones AT and NO (scripts/open_ports.sh)
  python scripts/carbon_demo.py --zones AT,NO,PL           # other zones, as in ZONES of scripts/minikube_zones.sh
  python scripts/carbon_demo.py --no-pause                 # run straight through, e.g. for a rehearsal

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
DIRTY_INTENSITY = 400.0  # gCO2/kWh, above the RED threshold (300), so the level is RED
CLEAN_INTENSITY = 80.0  # gCO2/kWh, below the GREEN threshold (150), so the level is GREEN
WORSE_INTENSITY = 250.0  # gCO2/kWh for the other zones in step 4: at least 50 worse than NO, so the switch rule applies
TARGET_ZONE = "NO"  # step 4 moves llm-large here (cleanest zone in the story)
DEFAULT_ZONES = ("AT", "NO")  # the zones of scripts/minikube_zones.sh without ZONES
ZONE_WAIT_S = 720.0  # 2 checks at the default interval (2 x 300 s) plus 2 minutes for the move
STATUS_POLL_S = 10.0  # how often step 4 asks for the zone; cheap, the controller only decides at its own checks
HTTP_TIMEOUT_S = 5.0  # all services run locally; no answer within 5 s means they are down
UNAUTHORIZED = (401, 403)  # the Scaler's answer to a missing or wrong X-Scaler-Token
UNPROCESSABLE = 422  # the Carbon Controller's answer to a zone it does not know

CARBON_HINT = (
    "Start it with 'docker compose up -d', or for minikube run 'scripts/open_ports.sh' in a second terminal. "
    "Use --carbon-url if it runs somewhere else."
)
SCALER_HINT = (
    "The demo goes on without the replica numbers. Start it with 'docker compose up -d', or for minikube run "
    "'scripts/open_ports.sh'. Use --scaler-url if needed."
)
TOKEN_HINT = (
    "The Scaler refused the token. Pass --scaler-token (compose: dev-token; minikube: the SCALER_TOKEN in the "
    "fairtag-secrets Secret). The demo goes on without the replica numbers."
)
ZONES_HINT = (
    "The zone switch needs zones: deploy with zones.enabled=true (see scripts/minikube_zones.sh) and pass the "
    "same zones to --zones. docker compose has no zones, so run the demo there without --zones."
)
RESTART_HINT = (
    "Restart the carbon-controller to start again in the first zone "
    "(kubectl rollout restart -n fairtag deployment/carbon-controller)."
)


class ServiceError(RuntimeError):
    """A service did not give a usable answer. `status` is the HTTP status (None = not reachable)."""

    def __init__(self, message: str, status: int | None = None) -> None:
        super().__init__(message)
        self.status = status


Request = Callable[..., dict]


def http_json(
    method: str, url: str, body: dict | None = None, headers: dict | None = None, timeout: float = HTTP_TIMEOUT_S
) -> dict:
    """One HTTP call that returns JSON; every failure becomes a ServiceError."""
    data = json.dumps(body).encode() if body is not None else None
    req = urllib.request.Request(url, data=data, method=method, headers={"Content-Type": "application/json"})
    for key, value in (headers or {}).items():
        req.add_header(key, value)
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            try:
                return json.load(resp)
            except ValueError as exc:
                raise ServiceError(f"{url!r} did not answer with JSON ({exc})", resp.status) from exc
    except urllib.error.HTTPError as exc:
        detail = exc.read().decode(errors="replace")[:200]
        raise ServiceError(f"{method} {url!r} answered {exc.code}: {detail}", exc.code) from exc
    except (urllib.error.URLError, TimeoutError, OSError) as exc:
        raise ServiceError(f"{url!r} is not reachable ({exc})") from exc


class Demo:
    """The demo story against a running Carbon Controller and Scaler.

    `zones` is empty without zones (docker compose); then every value goes to the controller's current zone.
    Input, output, waiting and the clock are passed in, so the tests run without services or real time.
    """

    def __init__(
        self,
        carbon_url: str,
        scaler_url: str,
        scaler_token: str = "",
        zones: tuple[str, ...] = (),
        pause: bool = True,
        zone_wait_s: float = ZONE_WAIT_S,
        poll_s: float = STATUS_POLL_S,
        request: Request = http_json,
        out: Callable[[str], None] = print,
        ask: Callable[[str], str] = input,
        sleep: Callable[[float], None] = time.sleep,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        self.carbon_url = carbon_url.rstrip("/")
        self.scaler_url = scaler_url.rstrip("/")
        self.scaler_token = scaler_token
        self.zones = zones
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

    def simulate_everywhere(self, intensity: float) -> None:
        """Same value in every zone, so no zone is better and llm-large stays where it is."""
        if not self.zones:
            self.simulate(intensity)
        for zone in self.zones:
            self.simulate(intensity, zone)

    def llm_large(self) -> str:
        """Replicas (and zone) of llm-large from the Scaler, or 'not available' (with a hint the first time)."""
        headers = {"X-Scaler-Token": self.scaler_token} if self.scaler_token else {}
        try:
            data = self.request("GET", f"{self.scaler_url}/scale/{LARGE_MODEL}", None, headers)
        except ServiceError as exc:
            if not self._scaler_warned:
                self._scaler_warned = True
                hint = TOKEN_HINT if exc.status in UNAUTHORIZED else SCALER_HINT
                self.out(f"  (Scaler: {exc}. {hint})")
            return "not available"
        text = f"{data.get('replicas')} replica(s)"
        if data.get("ready_replicas") is not None:
            text += f", {data['ready_replicas']} ready"
        if data.get("zone"):
            text += f", zone {data['zone']}"
        return text

    # -------------------------------------------------------------- output
    def show_state(self) -> dict:
        """Print level, tier, reports and llm-large; returns GET /carbon/status."""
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
    # Each step raises ServiceError if the Carbon Controller fails; run() catches it.
    def step_start(self) -> None:
        """Step 1: show the state as it is."""
        self.step(1, "Start", "FairTag asks the Carbon Controller how clean the electricity is right now.")
        self.show_state()

    def step_dirty(self) -> None:
        """Step 2: RED everywhere."""
        self.step(
            2,
            "Dirty grid",
            f"The grid is dirty now ({DIRTY_INTENSITY:.0f} gCO2/kWh), so FairTag uses the small model, "
            "holds back reports and switches the large model off.",
        )
        self.simulate_everywhere(DIRTY_INTENSITY)
        self.show_state()

    def step_clean(self) -> None:
        """Step 3: GREEN everywhere."""
        self.step(
            3,
            "Clean grid",
            f"Now there is lots of clean electricity ({CLEAN_INTENSITY:.0f} gCO2/kWh), so the large model is "
            "switched on again and waiting reports may run.",
        )
        self.simulate_everywhere(CLEAN_INTENSITY)
        self.show_state()

    def step_zone(self) -> bool:
        """Step 4: True once llm-large is in TARGET_ZONE, False if it did not move within zone_wait_s."""
        others = ", ".join(zone for zone in self.zones if zone != TARGET_ZONE)
        self.step(
            4,
            "Zone switch",
            f"The grid in {others} gets worse ({WORSE_INTENSITY:.0f} gCO2/kWh) while {TARGET_ZONE} is very clean "
            f"({CLEAN_INTENSITY:.0f} gCO2/kWh). The controller moves the large model to {TARGET_ZONE}, but only "
            f"after {TARGET_ZONE} is better at 2 checks in a row, because restarting the model also costs energy.",
        )
        for zone in self.zones:
            self.simulate(CLEAN_INTENSITY if zone == TARGET_ZONE else WORSE_INTENSITY, zone)
        status = self.carbon("/carbon/status")
        if status.get("zone") == TARGET_ZONE:
            self.out(
                f"  {LARGE_MODEL} is already in {TARGET_ZONE} from an earlier run, so nothing moves. {RESTART_HINT}"
            )
            self.show_state()
            return True
        deadline = self.clock() + self.zone_wait_s
        while status.get("zone") != TARGET_ZONE:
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
        # The level comes from the new zone right away: its value was set by hand, so it counts as confirmed.
        self.out(f"  Moved to {TARGET_ZONE}: the large model now runs where the electricity is cleanest.")
        self.show_state()
        return True

    def run(self) -> int:
        """The whole story: 0 if it finished, 1 if a service failed or the presenter stopped it (Ctrl+C)."""
        steps = [self.step_start, self.step_dirty, self.step_clean]
        try:
            for i, step in enumerate(steps):
                step()
                if i < len(steps) - 1 or self.zones:
                    self.wait_for_enter()
            if self.zones and not self.step_zone():
                return 1
        except ServiceError as exc:
            if exc.status == UNPROCESSABLE and self.zones:
                self.out(f"\nThe Carbon Controller does not know these zones: {exc}\n{ZONES_HINT}")
            elif exc.status is None:
                self.out(f"\nThe Carbon Controller did not answer: {exc}\n{CARBON_HINT}")
            else:
                self.out(f"\nThe Carbon Controller did not give a usable answer: {exc}")
            return 1
        except (KeyboardInterrupt, EOFError):
            self.out("\nDemo stopped.")
            return 1
        self.out("\nDemo finished.")
        return 0


def parse_zones(value: str) -> tuple[str, ...]:
    """'at, no' -> ('AT', 'NO')."""
    return tuple(zone.strip().upper() for zone in value.split(",") if zone.strip())


def main(argv: list[str] | None = None, request: Request = http_json) -> int:
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    env = os.environ.get
    p.add_argument("--carbon-url", default=env("CARBON_URL", "http://localhost:8001"), help="Carbon Controller")
    p.add_argument("--scaler-url", default=env("SCALER_URL", "http://localhost:8002"), help="Scaler")
    p.add_argument(
        "--scaler-token",
        default=env("SCALER_TOKEN", ""),
        help="X-Scaler-Token (compose: dev-token; minikube: SCALER_TOKEN from the fairtag-secrets Secret)",
    )
    p.add_argument("--no-pause", action="store_true", help="do not wait for Enter between the steps")
    p.add_argument(
        "--zones",
        nargs="?",
        const=",".join(DEFAULT_ZONES),
        default="",
        type=str,
        help=f"also show the zone switch (needs zones.enabled=true); zone list, default {','.join(DEFAULT_ZONES)}",
    )
    p.add_argument("--zone-wait", type=float, default=ZONE_WAIT_S, help="max. seconds to wait for the zone switch")
    args = p.parse_args(argv)
    zones = parse_zones(args.zones)
    if zones and (TARGET_ZONE not in zones or len(zones) < 2):
        p.error(f"--zones needs {TARGET_ZONE} and at least one other zone, got {args.zones!r}")

    demo = Demo(
        args.carbon_url,
        args.scaler_url,
        args.scaler_token,
        zones=zones,
        pause=not args.no_pause,
        zone_wait_s=args.zone_wait,
        request=request,
    )
    return demo.run()


if __name__ == "__main__":  # pragma: no cover
    sys.exit(main())
