import pytest

from mimir import (
    FakeLLM,
    FakeRetriever,
    FakeVerifier,
    RetrievedItem,
    SearchFilters,
    SubQuestion,
    VerdictModel,
)
from mimir.engine.schemas import PlanOutput
from mimir.ports import LLMCallError


def item(title: str = "Item") -> RetrievedItem:
    return RetrievedItem(
        title=title,
        url=None,
        doi=None,
        snippet=None,
        full_text=None,
        source_type="web",
        published=None,
        provenance="fake",
    )


def test_fake_llm_returns_scripted_instances_in_order():
    first = SubQuestion(id="sq-1", text="First?")
    second = SubQuestion(id="sq-2", text="Second?")
    fake = FakeLLM({SubQuestion: [first, second]})

    assert fake.complete_structured("one", SubQuestion) is first
    assert fake.complete_structured("two", SubQuestion) is second
    assert fake.calls == [("one", SubQuestion), ("two", SubQuestion)]


def test_fake_llm_raises_for_unscripted_schema_and_exhausted_queue():
    fake = FakeLLM({SubQuestion: []})
    with pytest.raises(AssertionError, match="Unknown schema"):
        fake.complete_structured("prompt", VerdictModel)
    with pytest.raises(AssertionError, match="exhausted"):
        fake.complete_structured("prompt", SubQuestion)


def test_fake_llm_rejects_wrong_scripted_type():
    fake = FakeLLM({SubQuestion: [VerdictModel(verdict="verified", evidence_quote="Quote")]})
    with pytest.raises(AssertionError, match="not an instance"):
        fake.complete_structured("prompt", SubQuestion)


def test_fake_retriever_returns_empty_for_unknown_query_and_records_calls():
    known = item()
    filters = SearchFilters(limit=3)
    fake = FakeRetriever("fake", {"known": [known]}, texts={"Item": "Full text"})

    assert fake.search("unknown", filters) == []
    assert fake.search("known", filters) == [known]
    assert fake.calls == [("unknown", filters), ("known", filters)]
    assert fake.fetch_text(known) == "Full text"
    assert fake.fetch_text(item("Missing")) is None


def test_fake_verifier_uses_scripted_verdict_or_contained_default():
    scripted = VerdictModel(verdict="refuted", evidence_quote="No")
    fake = FakeVerifier({"known": scripted})

    assert fake.verify("known", "Source") is scripted
    assert fake.verify("unknown", "A source text").evidence_quote == "A source text"


@pytest.mark.parametrize("source_text", ["", " \n\t "])
def test_fake_verifier_rejects_empty_default_source_text(source_text):
    fake = FakeVerifier({"scripted": VerdictModel(verdict="refuted", evidence_quote="No")})

    with pytest.raises(ValueError, match="source_text"):
        fake.verify("unknown", source_text)
    assert fake.verify("scripted", source_text).verdict == "refuted"


def test_fake_llm_raises_scripted_exception():
    llm = FakeLLM({PlanOutput: [LLMCallError("boom")]})

    with pytest.raises(LLMCallError, match="boom"):
        llm.complete_structured("prompt", PlanOutput)


def test_fake_retriever_raises_scripted_search_error():
    retriever = FakeRetriever("fake", {}, search_errors={"q": RuntimeError("down")})

    with pytest.raises(RuntimeError, match="down"):
        retriever.search("q", SearchFilters())

    assert retriever.calls == [("q", SearchFilters())]


def test_fake_retriever_raises_scripted_fetch_error():
    retriever = FakeRetriever("fake", {}, fetch_errors={"Source": RuntimeError("fetch down")})
    item = RetrievedItem(
        title="Source",
        url=None,
        doi=None,
        snippet=None,
        full_text=None,
        source_type="web",
        published=None,
        provenance="fake",
    )

    with pytest.raises(RuntimeError, match="fetch down"):
        retriever.fetch_text(item)
