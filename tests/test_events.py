import pytest
from pydantic import ValidationError

from mimir import (
    CoverageMapped,
    GapDetected,
    IterationStarted,
    LoopStopped,
    QuoteRejected,
    SourcesRetrieved,
)


@pytest.mark.parametrize(
    "event",
    [
        IterationStarted(iteration=1),
        SourcesRetrieved(total=2, new_this_iteration=1),
        CoverageMapped(strengths={"sq-1": "thin"}),
        GapDetected(sub_question_id="sq-1"),
        QuoteRejected(finding_text="Claim", reason="Not contained"),
        LoopStopped(reason="coverage"),
    ],
)
def test_events_are_frozen_and_json_serializable(event):
    assert isinstance(event.model_dump_json(), str)
    with pytest.raises(ValidationError):
        setattr(event, next(iter(type(event).model_fields)), "changed")
