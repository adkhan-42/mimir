import pytest
from pydantic import ValidationError

from mimir import RecencyWindow, ResearchScope, SearchFilters


def test_models_forbid_extra_fields(valid_model_payloads):
    for model, payload in valid_model_payloads:
        with pytest.raises(ValidationError):
            model(**payload, unexpected=True)


@pytest.mark.parametrize("model", [RecencyWindow, SearchFilters])
def test_year_min_must_not_exceed_year_max(model):
    with pytest.raises(ValidationError):
        model(year_min=2026, year_max=2020)


def test_research_scope_strips_topic():
    assert ResearchScope(topic="  A topic  ").topic == "A topic"
