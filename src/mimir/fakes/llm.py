from ..base import DocModelBase
from ..ports import StructuredOutputError


class FakeLLM:
    def __init__(
        self, scripted: dict[type[DocModelBase], list[DocModelBase | StructuredOutputError]]
    ) -> None:
        self.scripted = {schema: list(responses) for schema, responses in scripted.items()}
        self.calls: list[tuple[str, type[DocModelBase]]] = []

    def complete_structured[T: DocModelBase](self, prompt: str, schema: type[T]) -> T:
        self.calls.append((prompt, schema))
        if schema not in self.scripted:
            raise AssertionError(f"Unknown schema: {schema.__name__}")
        if not self.scripted[schema]:
            raise AssertionError(f"Scripted queue exhausted for schema: {schema.__name__}")
        response = self.scripted[schema].pop(0)
        if isinstance(response, StructuredOutputError):
            raise response
        if not isinstance(response, schema):
            raise AssertionError(f"Scripted response is not an instance of {schema.__name__}")
        return response
