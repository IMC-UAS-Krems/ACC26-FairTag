"""Material quality weights loaded from configuration, not from a database (owner: Irena, ADR-015).

Default file: `material_weights.yaml` next to this module (baked into the image).
A change to the weights is released as a new version (ADR-015); MATERIAL_WEIGHTS_FILE
can point to another file for local experiments.

The scoring formula itself (M = sum(share x value), Q = P / M, ...) is
implemented by the backend team; it should only read values through
`MaterialWeights.value()`.
"""

import re
from dataclasses import dataclass
from functools import lru_cache
from pathlib import Path

import yaml

DEFAULT_FILE = Path(__file__).with_name("material_weights.yaml")
MIN_VALUE, MAX_VALUE = 0, 10


class MaterialWeightsError(ValueError):
    """The weights file is missing, malformed or contains invalid values."""


def normalise(name: str) -> str:
    """'Organic Cotton' / 'organic-cotton' / ' organic_cotton ' -> 'organic_cotton'."""
    return re.sub(r"[\s\-]+", "_", name.strip().lower())


@dataclass(frozen=True)
class MaterialWeights:
    values: dict[str, float]

    def value(self, material: str) -> float:
        key = normalise(material)
        if key not in self.values:
            raise KeyError(f"unknown material {material!r}; add it to the material weights config")
        return self.values[key]


def load_material_weights(path: str | Path | None = None) -> MaterialWeights:
    path = Path(path) if path else DEFAULT_FILE
    try:
        raw = yaml.safe_load(path.read_text(encoding="utf-8"))
    except (OSError, yaml.YAMLError) as exc:
        raise MaterialWeightsError(f"cannot read material weights from {path}: {exc}") from exc

    materials = raw.get("materials") if isinstance(raw, dict) else None
    if not isinstance(materials, dict) or not materials:
        raise MaterialWeightsError(f"{path}: expected a non-empty 'materials:' mapping")

    values: dict[str, float] = {}
    for name, value in materials.items():
        if isinstance(value, bool) or not isinstance(value, int | float):
            raise MaterialWeightsError(f"{path}: value for {name!r} must be a number, got {value!r}")
        if not MIN_VALUE <= value <= MAX_VALUE:
            raise MaterialWeightsError(f"{path}: value for {name!r} must be between {MIN_VALUE} and {MAX_VALUE}")
        values[normalise(str(name))] = float(value)
    return MaterialWeights(values)


@lru_cache(maxsize=1)
def get_material_weights() -> MaterialWeights:
    """Loaded once per process (the config only changes with a restart/redeploy)."""
    from fairtag.config import get_settings

    return load_material_weights(get_settings().material_weights_file)
