import os
from pathlib import Path

from conftest import make_valid_report

from mimir import ResearchReport

GOLDEN_PATH = Path(__file__).parent / "golden" / "report_v1.json"


def test_report_json_round_trips_and_matches_generated_golden():
    original = make_valid_report()
    # stop_reason is excluded so the frozen v1 golden (a legacy report without
    # the field) stays byte-identical; validation still proves legacy JSON loads.
    serialized = original.model_dump_json(exclude={"stop_reason"})
    restored = ResearchReport.model_validate_json(serialized)

    assert restored == original
    if os.environ.get("GOLDEN_OVERWRITE") == "1":
        GOLDEN_PATH.write_text(serialized, encoding="utf-8")
    assert serialized == GOLDEN_PATH.read_text(encoding="utf-8")
