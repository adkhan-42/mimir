from typing import assert_type

import mimir
from mimir import FakeLLM, FakeRetriever, FakeVerifier, Retriever, SubQuestion


def _use_retriever(retriever: Retriever) -> str:
    return retriever.name


def test_fakes_satisfy_ports_structurally():
    retriever = FakeRetriever("fake", {})
    llm = FakeLLM({SubQuestion: [SubQuestion(id="sq-1", text="Question?")]})
    verifier = FakeVerifier()

    assert _use_retriever(retriever) == "fake"
    assert isinstance(retriever, Retriever)
    assert isinstance(llm, mimir.LLMClient)
    assert isinstance(verifier, mimir.Verifier)
    assert_type(llm.complete_structured("prompt", SubQuestion), SubQuestion)


def test_public_api_has_only_contract_exports_and_no_engine_symbols():
    assert set(mimir.__all__) == {
        "SCHEMA_VERSION",
        "compile",
        "Budget",
        "DocModelBase",
        "VersionedModel",
        "RecencyWindow",
        "ResearchScope",
        "SearchFilters",
        "RetrievedItem",
        "SourceRef",
        "SubQuestion",
        "Verification",
        "Finding",
        "Coverage",
        "Contradiction",
        "RabbitHole",
        "ThemeSynthesis",
        "Narrative",
        "FunnelStage",
        "ResearchReport",
        "VerdictModel",
        "Retriever",
        "LLMClient",
        "LLMCallError",
        "StructuredOutputError",
        "Verifier",
        "OnEvent",
        "MimirEvent",
        "IterationStarted",
        "InvalidLLMOutput",
        "SourcesRetrieved",
        "CoverageMapped",
        "FetchFailed",
        "GapDetected",
        "QuoteRejected",
        "SearchFailed",
        "LoopStopped",
        "AnnotationFailed",
        "NarrativeFailed",
        "FakeRetriever",
        "FakeLLM",
        "FakeVerifier",
        "normalize_text",
        "quote_contained",
    }
    assert hasattr(mimir, "compile")
    assert not hasattr(mimir, "dedupe")
