"""Carbon Controller settings (owner: Jessica, ADR-001). Everything comes from environment variables.

In Kubernetes they come from the `fairtag-config` ConfigMap and the
`fairtag-secrets` Secret; in docker-compose from the `environment:` block.
The defaults are the values from docs/carbon/carbon-design.md.
"""

import os
from collections.abc import Mapping
from dataclasses import dataclass, field


@dataclass(frozen=True)
class Settings:
    # Levels (ADR-001)
    green_below: float = 150.0  # gCO2/kWh, GREEN below this
    red_above: float = 300.0  # gCO2/kWh, RED above this
    confirmations: int = 2  # real readings in a row before the level changes
    poll_interval_s: int = 300  # one reading every 5 minutes

    # Zones (ADR-018). Empty `zones` = zone switching is off, only initial_zone is used.
    initial_zone: str = "AT"
    zones: tuple[str, ...] = ()
    zone_prices: dict[str, float] = field(default_factory=dict)  # simulated price per zone
    zone_min_advantage: float = 50.0  # gCO2/kWh a new zone must be better (also the tie-break range)
    zone_cooldown_s: int = 900  # max. one move every 15 minutes

    # Signal (ADR-017)
    simulated_intensity: float | None = 200.0  # start value for every zone; None = no value
    electricitymaps_api_key: str = ""  # empty = Electricity Maps is not called
    electricitymaps_url: str = "https://api.electricitymap.org/v3"

    # Scaler (ADR-008, ADR-016). Empty URL = no scaling calls (e.g. unit tests).
    scaler_url: str = ""
    scaler_token: str = ""
    http_timeout_s: float = 5.0

    @property
    def allowed_zones(self) -> tuple[str, ...]:
        return self.zones or (self.initial_zone,)

    @classmethod
    def from_env(cls, env: Mapping[str, str] | None = None) -> "Settings":
        env = os.environ if env is None else env
        d = cls()

        def get(name: str, default):
            return env.get(name, default)

        simulated = get("CARBON_SIMULATED_INTENSITY", d.simulated_intensity)
        return cls(
            green_below=float(get("CARBON_GREEN_BELOW", d.green_below)),
            red_above=float(get("CARBON_RED_ABOVE", d.red_above)),
            confirmations=int(get("CARBON_CONFIRMATIONS", d.confirmations)),
            poll_interval_s=int(get("CARBON_POLL_INTERVAL_S", d.poll_interval_s)),
            initial_zone=get("FAIRTAG_INITIAL_ZONE", "") or d.initial_zone,
            zones=_split(get("FAIRTAG_ZONES", "")),
            zone_prices=_prices(get("CARBON_ZONE_PRICES", "")),
            zone_min_advantage=float(get("CARBON_ZONE_MIN_ADVANTAGE", d.zone_min_advantage)),
            zone_cooldown_s=int(get("CARBON_ZONE_COOLDOWN_S", d.zone_cooldown_s)),
            simulated_intensity=None if simulated in ("", None) else float(simulated),
            electricitymaps_api_key=get("ELECTRICITYMAPS_API_KEY", d.electricitymaps_api_key),
            electricitymaps_url=get("ELECTRICITYMAPS_URL", d.electricitymaps_url),
            scaler_url=get("SCALER_URL", d.scaler_url),
            scaler_token=get("SCALER_TOKEN", d.scaler_token),
            http_timeout_s=float(get("HTTP_TIMEOUT_S", d.http_timeout_s)),
        )


def _split(value: str) -> tuple[str, ...]:
    """'AT, NO,PL' -> ('AT', 'NO', 'PL')"""
    return tuple(z.strip() for z in value.split(",") if z.strip())


def _prices(value: str) -> dict[str, float]:
    """'AT:0.20,NO:0.15' -> {'AT': 0.2, 'NO': 0.15}"""
    prices = {}
    for item in _split(value):
        zone, _, price = item.partition(":")
        prices[zone.strip()] = float(price)
    return prices
