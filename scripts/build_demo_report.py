"""Builds the frontend's demo audit: the sample audit plus a full report from the real report generator.

    python scripts/build_demo_report.py

Input:  docs/data-ai/sample_audit.json (Irena)
Output: services/frontend/src/fairtag_frontend/demo_audit.json, the audit JSON the API
        sends when a report is complete (docs/api/api-spec.md), used by the demo mode.

The comments come from a fake LLM with fixed texts, so no model is needed and
the file is the same on every run. tests/test_frontend_client.py fails if the
file is out of date with the report generator.
"""

import json
from pathlib import Path

from fairtag.domain import ModelTier
from fairtag.report_generator import PlotlyReportGenerator

ROOT = Path(__file__).parents[1]
SAMPLE_AUDIT = ROOT / "docs" / "data-ai" / "sample_audit.json"
DEMO_AUDIT = ROOT / "services" / "frontend" / "src" / "fairtag_frontend" / "demo_audit.json"
DEMO_MODEL = "demo (fake LLM)"  # shown as the comment's author, so nobody mistakes it for a real model

# Fixed comments per chart, chosen by the start of the chart title the generator puts in the prompt.
DEMO_COMMENTS = {
    "Score per product type": "T-shirts have the lowest score, so the biggest gaps. Jeans are close to fair.",
    "Biggest gaps": "Women pay more for the same quality in three pairs, men in one. "
    "The biggest gap is a t-shirt pair at 56 %.",
    "Cause of each gap": "Two gaps come from the material, one from the price and one from both. "
    "One t-shirt pair has no gap.",
}


class FakeLLM:
    """Stands in for OllamaClient: answers with the fixed comment for the chart in the prompt."""

    model = DEMO_MODEL

    def chat(self, system: str, user: str) -> str:
        title = user.removeprefix("Chart: ")
        comment = next(text for start, text in DEMO_COMMENTS.items() if title.startswith(start))
        return json.dumps({"comment": comment})


def build_demo_audit() -> dict:
    """The sample audit with status complete and the generated report."""
    audit = json.loads(SAMPLE_AUDIT.read_text())
    generator = PlotlyReportGenerator(FakeLLM(), FakeLLM())
    report = generator.generate(audit["result"], ModelTier(audit["model_tier"]))
    return {**audit, "status": "complete", "report": report}


def main(path: Path = DEMO_AUDIT) -> None:
    path.write_text(json.dumps(build_demo_audit(), indent=1) + "\n")
    print(f"wrote {path}")


if __name__ == "__main__":
    main()
