import httpx
import pydantic_ai
import pytest
from pydantic import Field
from pydantic_ai.messages import ModelResponse, ToolCallPart
from pydantic_ai.models.function import FunctionModel

from mimir import DocModelBase
from mimir.adapters.pydantic_ai_llm import PydanticAILLM
from mimir.ports import LLMCallError, LLMClient, StructuredOutputError


class ScriptedOutput(DocModelBase):
    answer: str = Field(min_length=1)
    score: int


_REAL_AGENT = pydantic_ai.Agent


def _scripted(ctx, request) -> ModelResponse:
    return ModelResponse(
        parts=[ToolCallPart(tool_name="final_result", args={"answer": "42", "score": 42})]
    )


def _exploding(ctx, request) -> ModelResponse:
    raise RuntimeError("model exploded")


def _agent_with(function, output_type):
    return _REAL_AGENT(FunctionModel(function), output_type=output_type)


def test_10_complete_structured_returns_validated_schema_instance(monkeypatch):
    monkeypatch.setattr(
        pydantic_ai,
        "Agent",
        lambda model, output_type, retries=None: _agent_with(_scripted, output_type),
    )

    llm = PydanticAILLM(model="openai:gpt-5")
    result = llm.complete_structured("prompt", ScriptedOutput)

    assert isinstance(result, ScriptedOutput)
    assert result.model_dump() == {"answer": "42", "score": 42}

    # Real string resolution (no seam): the "test" model needs no API key.
    real_path = PydanticAILLM(model="test").complete_structured("prompt", ScriptedOutput)
    assert isinstance(real_path, ScriptedOutput)


def test_11_model_resolution_ctor_arg_beats_env(monkeypatch):
    captured: list[str] = []

    class StubResult:
        output = None

    class StubAgent:
        def run_sync(self, prompt):
            return StubResult()

    def recording_agent(model, output_type, retries=None):
        captured.append(model)
        return StubAgent()

    monkeypatch.setattr(pydantic_ai, "Agent", recording_agent)
    monkeypatch.setenv("MIMIR_MODEL", "test")

    PydanticAILLM(model="openai:gpt-5").complete_structured("prompt", ScriptedOutput)
    assert captured == ["openai:gpt-5"]

    captured.clear()
    PydanticAILLM().complete_structured("prompt", ScriptedOutput)
    assert captured == ["test"]


def test_11_missing_model_and_env_raises_value_error(monkeypatch):
    monkeypatch.delenv("MIMIR_MODEL", raising=False)

    with pytest.raises(ValueError):
        PydanticAILLM()


def test_12_model_errors_propagate(monkeypatch):
    monkeypatch.setattr(
        pydantic_ai,
        "Agent",
        lambda model, output_type, retries=None: _agent_with(_exploding, output_type),
    )

    llm = PydanticAILLM(model="openai:gpt-5")
    with pytest.raises(RuntimeError, match="model exploded"):
        llm.complete_structured("prompt", ScriptedOutput)


def test_13_non_validation_model_behavior_propagates(monkeypatch):
    class StubAgent:
        def run_sync(self, prompt):
            raise pydantic_ai.exceptions.UnexpectedModelBehavior("content filtered")

    monkeypatch.setattr(
        pydantic_ai, "Agent", lambda model, output_type, retries=None: StubAgent()
    )

    llm = PydanticAILLM(model="openai:gpt-5")
    with pytest.raises(LLMCallError, match="content filtered"):
        llm.complete_structured("prompt", ScriptedOutput)


def test_14_output_retries_are_plumbed_into_the_agent(monkeypatch):
    captured: dict[str, object] = {}

    class StubResult:
        output = ScriptedOutput(answer="42", score=1)

    class StubAgent:
        def run_sync(self, prompt):
            return StubResult()

    def recording_agent(model, output_type, retries=None):
        captured["model"] = model
        captured["retries"] = retries
        return StubAgent()

    monkeypatch.setattr(pydantic_ai, "Agent", recording_agent)

    PydanticAILLM(model="openai:gpt-5", output_retries=5).complete_structured(
        "prompt", ScriptedOutput
    )
    assert captured == {"model": "openai:gpt-5", "retries": {"output": 5}}

    captured.clear()
    PydanticAILLM(model="openai:gpt-5").complete_structured("prompt", ScriptedOutput)
    assert captured == {"model": "openai:gpt-5", "retries": {"output": 3}}


def test_15_real_retry_path_recovers_after_malformed_then_valid(monkeypatch):
    calls: list[object] = []

    def flaky(ctx, request) -> ModelResponse:
        calls.append(request)
        if len(calls) == 1:
            return ModelResponse(
                parts=[ToolCallPart(tool_name="final_result", args={"nope": 1})]
            )
        return ModelResponse(
            parts=[ToolCallPart(tool_name="final_result", args={"answer": "42", "score": 42})]
        )

    monkeypatch.setattr(
        pydantic_ai,
        "Agent",
        lambda model, output_type, retries=None: _REAL_AGENT(
            FunctionModel(flaky), output_type=output_type, retries=retries
        ),
    )

    llm = PydanticAILLM(model="openai:gpt-5", output_retries=1)
    result = llm.complete_structured("prompt", ScriptedOutput)

    assert result.model_dump() == {"answer": "42", "score": 42}
    assert len(calls) == 2


def test_15_exhausted_retries_surface_structured_output_error(monkeypatch):
    def always_malformed(ctx, request) -> ModelResponse:
        return ModelResponse(parts=[ToolCallPart(tool_name="final_result", args={"nope": 1})])

    monkeypatch.setattr(
        pydantic_ai,
        "Agent",
        lambda model, output_type, retries=None: _REAL_AGENT(
            FunctionModel(always_malformed), output_type=output_type, retries=retries
        ),
    )

    llm = PydanticAILLM(model="openai:gpt-5", output_retries=1)
    with pytest.raises(StructuredOutputError, match="Exceeded maximum output retries"):
        llm.complete_structured("prompt", ScriptedOutput)


def test_pydantic_ai_llm_conforms_to_llm_client_protocol():
    assert isinstance(PydanticAILLM(model="test"), LLMClient)


def test_16_transient_429_is_retried_then_succeeds(monkeypatch):
    attempts: list[int] = []
    sleeps: list[float] = []

    class StubResult:
        output = ScriptedOutput(answer="42", score=42)

    class FlakyAgent:
        def run_sync(self, prompt):
            attempts.append(1)
            if len(attempts) == 1:
                raise pydantic_ai.exceptions.ModelHTTPError(429, "openai:gpt-5", "rate limited")
            return StubResult()

    monkeypatch.setattr(
        pydantic_ai, "Agent", lambda model, output_type, retries=None: FlakyAgent()
    )

    llm = PydanticAILLM(model="openai:gpt-5", max_attempts=3, base_delay=1.0, sleep=sleeps.append)
    result = llm.complete_structured("prompt", ScriptedOutput)

    assert isinstance(result, ScriptedOutput)
    assert len(attempts) == 2
    assert sleeps == [1.0]


def test_17_exhausted_retries_raise_llm_call_error(monkeypatch):
    attempts: list[int] = []
    sleeps: list[float] = []

    class AlwaysDown:
        def run_sync(self, prompt):
            attempts.append(1)
            raise pydantic_ai.exceptions.ModelHTTPError(503, "openai:gpt-5", "unavailable")

    monkeypatch.setattr(
        pydantic_ai, "Agent", lambda model, output_type, retries=None: AlwaysDown()
    )

    llm = PydanticAILLM(model="openai:gpt-5", max_attempts=3, base_delay=1.0, sleep=sleeps.append)
    with pytest.raises(LLMCallError, match="503"):
        llm.complete_structured("prompt", ScriptedOutput)

    assert len(attempts) == 3
    assert sleeps == [1.0, 2.0]


def test_18_auth_error_is_not_retried(monkeypatch):
    attempts: list[int] = []

    class Unauthorized:
        def run_sync(self, prompt):
            attempts.append(1)
            raise pydantic_ai.exceptions.ModelHTTPError(401, "openai:gpt-5", "bad key")

    monkeypatch.setattr(
        pydantic_ai, "Agent", lambda model, output_type, retries=None: Unauthorized()
    )

    llm = PydanticAILLM(model="openai:gpt-5", max_attempts=3, base_delay=1.0, sleep=lambda s: None)
    with pytest.raises(LLMCallError, match="401"):
        llm.complete_structured("prompt", ScriptedOutput)

    assert len(attempts) == 1


def test_19_transport_error_is_retried_then_raises_llm_call_error(monkeypatch):
    attempts: list[int] = []

    class NoNetwork:
        def run_sync(self, prompt):
            attempts.append(1)
            raise httpx.ConnectError("connection refused")

    monkeypatch.setattr(
        pydantic_ai, "Agent", lambda model, output_type, retries=None: NoNetwork()
    )

    llm = PydanticAILLM(model="openai:gpt-5", max_attempts=2, base_delay=0.0, sleep=lambda s: None)
    with pytest.raises(LLMCallError, match="connection refused"):
        llm.complete_structured("prompt", ScriptedOutput)

    assert len(attempts) == 2


def test_20_agent_run_error_surfaces_as_llm_call_error(monkeypatch):
    attempts: list[int] = []

    class QuotaExceeded:
        def run_sync(self, prompt):
            attempts.append(1)
            raise pydantic_ai.exceptions.UsageLimitExceeded("quota exhausted")

    monkeypatch.setattr(
        pydantic_ai, "Agent", lambda model, output_type, retries=None: QuotaExceeded()
    )

    llm = PydanticAILLM(model="openai:gpt-5", max_attempts=3, base_delay=1.0, sleep=lambda s: None)
    with pytest.raises(LLMCallError, match="quota exhausted"):
        llm.complete_structured("prompt", ScriptedOutput)

    assert len(attempts) == 1


def test_21_max_attempts_zero_raises_value_error():
    with pytest.raises(ValueError, match="max_attempts must be >= 1"):
        PydanticAILLM(model="openai:gpt-5", max_attempts=0)
