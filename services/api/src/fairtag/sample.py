"""Sample audit for a fictional brand, so the report and frontend can be built
before the matching agent and the database exist (owner: Irena).

    python -m fairtag.sample            # print the JSON
    python -m fairtag.sample out.json   # write it to a file

The committed copy is docs/data-ai/sample_audit.json; a test checks that it
still matches this code, so the sample always shows the real output format.
"""

import json
import sys

from fairtag.domain import AuditStatus, Gender, ModelTier, Pair, Product
from fairtag.scoring import score_catalogue

BRAND = "demo-basics"  # fictional brand


def _p(pid: str, name: str, category: str, gender: Gender, price: float, materials: dict[str, float]) -> Product:
    return Product(pid, BRAND, name, category, gender, price, materials)


W, M = Gender.WOMEN, Gender.MEN


def sample_pairs() -> list[Pair]:
    """Five pairs that show the typical cases: fair, pink tax, cheaper material, men pay more."""
    return [
        Pair(
            _p("W-TS-01", "Essential Crew T-Shirt Women", "t-shirt", W, 19.99, {"cotton": 1.0}),
            _p("M-TS-01", "Essential Crew T-Shirt Men", "t-shirt", M, 19.99, {"cotton": 1.0}),
            0.97,
            "Same cut and fabric, crew neck, short sleeves.",
        ),
        Pair(
            _p("W-TS-02", "Relaxed Tee Women", "t-shirt", W, 24.99, {"cotton": 0.6, "polyester": 0.4}),
            _p("M-TS-02", "Relaxed Tee Men", "t-shirt", M, 19.99, {"cotton": 1.0}),
            0.91,
            "Both relaxed fit basic tees; women's version has a polyester blend.",
        ),
        Pair(
            _p("W-HO-01", "Zip Hoodie Women", "hoodie", W, 39.99, {"cotton": 0.5, "polyester": 0.5}),
            _p("M-HO-01", "Zip Hoodie Men", "hoodie", M, 39.99, {"cotton": 0.8, "polyester": 0.2}),
            0.88,
            "Same zip hoodie design and price; women's version has more polyester.",
        ),
        Pair(
            _p("W-JE-01", "Straight Jeans Women", "jeans", W, 49.99, {"cotton": 0.98, "elastane": 0.02}),
            _p("M-JE-01", "Straight Jeans Men", "jeans", M, 49.99, {"cotton": 0.99, "elastane": 0.01}),
            0.95,
            "Straight-leg denim, nearly identical stretch content.",
        ),
        Pair(
            _p("W-JE-02", "Slim Jeans Women", "jeans", W, 39.99, {"cotton": 1.0}),
            _p("M-JE-02", "Slim Jeans Men", "jeans", M, 44.99, {"cotton": 1.0}),
            0.93,
            "Slim-fit rigid denim; men's version costs more.",
        ),
    ]


def sample_audit() -> dict:
    """The shape of an audit as GET /audits/{id} will return it (fixed values)."""
    return {
        "audit_id": "00000000-0000-0000-0000-000000000001",
        "brand_id": BRAND,
        "status": AuditStatus.REPORT_PENDING.value,
        "model_tier": ModelTier.SMALL.value,
        "model_name": "qwen2.5:0.5b",
        "created_at": "2026-11-25T16:00:00Z",
        "result": score_catalogue(BRAND, sample_pairs()).to_dict(),
    }


def to_json(data: dict) -> str:
    return json.dumps(data, indent=2, ensure_ascii=False) + "\n"


def main(argv: list[str] | None = None) -> int:
    argv = sys.argv[1:] if argv is None else argv
    text = to_json(sample_audit())
    if argv:
        with open(argv[0], "w", encoding="utf-8") as f:
            f.write(text)
    else:
        print(text, end="")
    return 0


if __name__ == "__main__":  # pragma: no cover
    sys.exit(main())
