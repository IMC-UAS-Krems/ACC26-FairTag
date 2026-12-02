"""The Carbon Controller's decisions (owner: Jessica, ADR-001, docs/carbon/carbon-design.md).

- Signal Provider: carbon intensity per zone from Electricity Maps, or the
  simulated value for that zone if Electricity Maps gives nothing (ADR-017).
- Policy Engine: GREEN / AMBER / RED. Every zone keeps its own count of
  readings in a row at the same level; a level is confirmed after
  `confirmations` of them. No value at all -> AMBER right away (ADR-001).
  On every level change it asks the Scaler to switch llm-large on (1) or
  off (0, RED). Until the Scaler has accepted that, every check asks again
  (a scaler restart, or a controller restart while llm-large is at 0).
- Zone Selector: moves llm-large to the greenest zone with POST /move on the
  Scaler (ADR-018).
- Metrics Exporter: Prometheus gauges and counters. carbon_intensity_gco2_per_kwh is the
  zone llm-large is in (team interface); carbon_zone_intensity_gco2_per_kwh{zone} has every zone.

One check:
1. Read every zone and update each zone's count.
2. Decide the zone (maybe move llm-large).
3. One level decision for the zone llm-large is in now. After a move this is
   the new zone's confirmed level; if it is not confirmed yet, the level stays.
4. If the Scaler has not accepted the replicas for this level yet, ask it again.

The controller only decides. It never talks to Kubernetes itself, and it never
raises because of the Scaler or Electricity Maps: it logs and tries again later.
"""

import logging
import math
import threading
import time
from collections.abc import Callable
from datetime import UTC, datetime

import httpx
from prometheus_client import REGISTRY, CollectorRegistry, Counter, Gauge, generate_latest

from fairtag_carbon.config import Settings

log = logging.getLogger("fairtag.carbon")

LEVEL_CODES = {"GREEN": 0, "AMBER": 1, "RED": 2}
LARGE_MODEL = "llm-large"


def classify(intensity: float, green_below: float, red_above: float) -> str:
    if intensity < green_below:
        return "GREEN"
    if intensity > red_above:
        return "RED"
    return "AMBER"


def _now() -> str:
    return datetime.now(UTC).isoformat(timespec="seconds")


class CarbonController:
    def __init__(
        self,
        settings: Settings,
        em_client: httpx.Client | None = None,
        scaler_client: httpx.Client | None = None,
        clock: Callable[[], float] = time.monotonic,
        registry: CollectorRegistry | None = None,
    ) -> None:
        self.settings = settings
        self._em = em_client or httpx.Client(timeout=settings.http_timeout_s)
        self._scaler = scaler_client or httpx.Client(timeout=settings.http_timeout_s)
        self._clock = clock
        self._lock = threading.RLock()

        start = settings.simulated_intensity
        self._simulated: dict[str, float] = {} if start is None else dict.fromkeys(settings.allowed_zones, start)

        # Start safe: AMBER, no value yet, llm-large where Helm put it.
        self._zone = settings.initial_zone
        self._level = "AMBER"
        self._intensity: float | None = None
        self._source = "none"
        self._since = _now()
        # Per zone: the level of the last readings and how many in a row (ADR-001).
        self._streaks: dict[str, tuple[str | None, int]] = {}
        self._move_target: str | None = None
        self._move_count = 0
        self._last_move: float | None = None
        # Replicas of llm-large the Scaler last accepted; None = not known yet (e.g. after a restart).
        self._scaled: int | None = None

        self.registry = registry or REGISTRY
        self._g_intensity = Gauge(
            "carbon_intensity_gco2_per_kwh", "Current grid carbon intensity", registry=self.registry
        )
        self._g_zone_intensity = Gauge(
            "carbon_zone_intensity_gco2_per_kwh",
            "Latest grid carbon intensity of every allowed zone (check or simulate)",
            ["zone"],
            registry=self.registry,
        )
        self._g_level = Gauge("carbon_level", "Carbon level: 0=GREEN, 1=AMBER, 2=RED", registry=self.registry)
        self._c_switches = Counter(
            "carbon_zone_switches_total", "Times llm-large was moved to another zone", registry=self.registry
        )

    # ------------------------------------------------------------ public
    def check(self) -> None:
        """One 5-minute reading: read every zone, decide the zone, then decide the level once."""
        readings = {zone: self._read(zone) for zone in self.settings.allowed_zones}  # network, outside the lock
        with self._lock:
            for zone, (value, _) in readings.items():
                self._count_reading(zone, value)
                self._g_zone_intensity.labels(zone=zone).set(math.nan if value is None else value)
            zone = self._zone
            if self.settings.zones:
                zone = self._select_zone({z: v for z, (v, _) in readings.items() if v is not None}) or zone
            self._intensity, self._source = readings[zone]
            self._decide_level(zone, self._intensity)
            self._ensure_scaled()

    def simulate(self, intensity: float, zone: str | None = None) -> dict:
        """Set a value by hand (demo, SLO test). Without a zone it is for the zone llm-large is in now.

        It changes the level right away only for the zone llm-large is in now. For another zone it
        counts as confirmed and is used once llm-large moves there.
        """
        with self._lock:
            zone = zone or self._zone
            if zone not in self.settings.allowed_zones:
                raise ValueError(f"zone must be one of {', '.join(self.settings.allowed_zones)}")
            self._simulated[zone] = intensity
            self._g_zone_intensity.labels(zone=zone).set(intensity)
            level = self._classify(intensity)
            self._streaks[zone] = (level, self.settings.confirmations)  # set by hand = confirmed
            if zone == self._zone:
                self._intensity, self._source = intensity, "simulated"
                self._set_level(level)
            return self.status()

    def status(self) -> dict:
        with self._lock:
            return {
                "level": self._level,
                "intensity": self._intensity,
                "zone": self._zone,
                "source": self._source,
                "since": self._since,
            }

    @property
    def level(self) -> str:
        return self._level

    def metrics(self) -> bytes:
        with self._lock:
            self._g_intensity.set(math.nan if self._intensity is None else self._intensity)
            self._g_level.set(LEVEL_CODES[self._level])
        return generate_latest(self.registry)

    def run_forever(self, stop: threading.Event) -> None:  # pragma: no cover - timing loop, check() is tested
        """Background loop: one check every poll_interval_s until `stop` is set."""
        while True:
            try:
                self.check()
            except Exception:
                log.exception("carbon check failed; trying again at the next interval")
            if stop.wait(self.settings.poll_interval_s):
                return

    # ------------------------------------------------- signal provider
    def _read(self, zone: str) -> tuple[float | None, str]:
        key = self.settings.electricitymaps_api_key
        if key:
            try:
                resp = self._em.get(
                    f"{self.settings.electricitymaps_url}/carbon-intensity/latest",
                    params={"zone": zone},
                    headers={"auth-token": key},
                )
                resp.raise_for_status()
                return float(resp.json()["carbonIntensity"]), "electricitymaps"
            except (httpx.HTTPError, ValueError, KeyError, TypeError) as exc:
                log.warning("Electricity Maps failed for %s (%s); using the simulated value", zone, exc)
        value = self._simulated.get(zone)
        return (value, "simulated") if value is not None else (None, "none")

    # --------------------------------------------------- policy engine
    def _classify(self, intensity: float) -> str:
        return classify(intensity, self.settings.green_below, self.settings.red_above)

    def _count_reading(self, zone: str, value: float | None) -> None:
        """One more reading in a row at this level for `zone`; no value starts again at 0."""
        if value is None:
            self._streaks[zone] = (None, 0)
            return
        level = self._classify(value)
        last, count = self._streaks.get(zone, (None, 0))
        self._streaks[zone] = (level, count + 1 if level == last else 1)

    def _decide_level(self, zone: str, value: float | None) -> None:
        """The one level decision per check: the confirmed level of `zone`, else no change."""
        if value is None:  # no value at all -> AMBER right away (fail-open)
            self._set_level("AMBER")
            return
        level, count = self._streaks[zone]
        if count >= self.settings.confirmations:
            self._set_level(level)

    def _set_level(self, level: str) -> None:
        if level == self._level:
            return
        log.info("level %s -> %s", self._level, level)
        self._level, self._since = level, _now()
        self._scale(0 if level == "RED" else 1, f"level {level}")

    # ---------------------------------------------------- zone selector
    def _select_zone(self, values: dict[str, float]) -> str | None:
        """Maybe move llm-large. Returns the new zone if it moved in this check, else None."""
        s = self.settings
        if not values:
            return None
        best = min(values.values())
        # Lowest CO2 wins; zones less than `zone_min_advantage` from the best count as a tie -> cheapest wins.
        close = [z for z, v in values.items() if v - best < s.zone_min_advantage]
        target = min(close, key=lambda z: (s.zone_prices.get(z, math.inf), values[z]))

        current = values.get(self._zone)
        if target == self._zone or (current is not None and current - values[target] < s.zone_min_advantage):
            self._move_target, self._move_count = None, 0
            return None

        if target == self._move_target:
            self._move_count += 1
        else:
            self._move_target, self._move_count = target, 1
        if self._move_count < s.confirmations:
            return None
        now = self._clock()
        if self._last_move is not None and now - self._last_move < s.zone_cooldown_s:
            return None  # cooldown: try again at the next check

        if not self._move(target):
            return None
        log.info("moved %s: %s -> %s", LARGE_MODEL, self._zone, target)
        self._zone, self._last_move = target, now
        self._move_target, self._move_count = None, 0
        self._c_switches.inc()
        return target

    # ---------------------------------------------------------- scaler
    def _post(self, path: str, body: dict) -> httpx.Response | None:
        if not self.settings.scaler_url:
            return None
        token = self.settings.scaler_token
        try:
            return self._scaler.post(
                f"{self.settings.scaler_url}{path}",
                json=body,
                headers={"X-Scaler-Token": token} if token else {},
            )
        except httpx.HTTPError as exc:
            log.warning("scaler %s failed: %s", path, exc)
            return None

    def _scale(self, replicas: int, reason: str) -> None:
        resp = self._post("/scale", {"deployment": LARGE_MODEL, "replicas": replicas, "reason": reason})
        if resp is not None and resp.is_error:
            log.warning("scaler refused /scale (%s): %s", resp.status_code, resp.text)
        accepted = resp is not None and not resp.is_error
        self._scaled = replicas if accepted else None  # None: ask again at the next check

    def _ensure_scaled(self) -> None:
        """Ask the Scaler again if it has not accepted the replicas for the current level yet.

        /scale is idempotent (no Kubernetes call when nothing changes), so a repeated call is cheap.
        Without a Scaler URL (local runs) there is nobody to ask.
        """
        wanted = 0 if self._level == "RED" else 1
        if self.settings.scaler_url and self._scaled != wanted:
            self._scale(wanted, f"level {self._level} (retry)")

    def _move(self, zone: str) -> bool:
        """True if the Scaler accepted the move. 409 (still busy) or errors -> try again next check."""
        resp = self._post("/move", {"deployment": LARGE_MODEL, "zone": zone, "reason": "greener zone"})
        if resp is None or resp.is_error:
            log.warning("move to %s not done (%s); retry at the next check", zone, resp and resp.status_code)
            return False
        return True
