# ADR-015: Material weights as configuration, not a database table

- **Status:** Accepted (team decision)
- **Date:** 23.11.2026
- **Implementation (28.11.2026):** Done. `material_weights.yaml` and `materials.py`, used by the scoring engine (`scoring.py`).

## Context

The scoring formula (ADR-005) needs a quality value for each material (linen 9, organic cotton 8, wool 8, cotton 6, recycled polyester 5, viscose 4, polyester 3, acrylic 2, elastane 2; added for the real shop data on 29.11.2026: cashmere 9, lyocell 6, modal 5, polyamide 4, elastomultiester 3). The Checkpoint 1 diagrams show a "Material Weights DB". The values are few, change rarely, and every change affects all scores, so it should be reviewed.

## Options

1. **A table in the database.** Can be changed at runtime, but changes are not reviewed or versioned, and a test must load the database.
2. **Hard-coded in the scoring code.** Simple, but mixes data and logic.
3. **A YAML configuration file in the repository, shipped in the API image, with an optional override by environment variable.**

## Decision

We use option 3.

- File: `services/api/src/fairtag/material_weights.yaml`.
- Loaded once per process by `fairtag.materials.get_material_weights()`. Names are normalised ("Organic Cotton" = `organic_cotton`).
- Checked at startup: every value must be a number from 0 to 10, and the file must not be empty. Otherwise the service does not start, instead of computing wrong scores.
- An unknown material raises an error, so it is never silently counted as 0.
- `MATERIAL_WEIGHTS_FILE` can point to another file, e.g. for experiments (local runs; the Helm chart uses the file in the image).

## Trade-offs

**Advantages**
- Every change goes through a pull request, CI tests and a new release (ADR-009), so the version on `/health` tells which weights were used.
- Scores stay reproducible (N1): the same version always uses the same weights.
- No database access needed in tests.

**Disadvantages**
- Changing a value needs a new release (or an override file); it can't be done in a UI.
- Different brands can't have different weights.

**Sustainability**

No database query per audit for the weights; they are read once at startup.

## Consequences

- The component diagram shows "Material Weights" as a component with the interface `MaterialWeights`, used by the Score Calculator, instead of the earlier "Material Weights DB" (updated 28.11.2026).
- Changing a weight changes the scores. The audit cache (ADR-004) is keyed by the catalogue version only, so an audit made before the change is still served for an unchanged catalogue; a new import (new catalogue version) is scored with the new weights. Weights change only with a release, and the release version is shown on `/health`. Adding the weights to the cache key is proposed to the data part (Irena).
