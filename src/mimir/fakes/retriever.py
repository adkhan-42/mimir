from ..items import RetrievedItem
from ..scope import SearchFilters


class FakeRetriever:
    def __init__(
        self,
        name: str,
        responses: dict[str, list[RetrievedItem]],
        texts: dict[str, str] = {},
    ) -> None:
        self.name = name
        self.responses = responses
        self.texts = texts
        self.calls: list[tuple[str, SearchFilters]] = []

    def search(self, query: str, filters: SearchFilters) -> list[RetrievedItem]:
        self.calls.append((query, filters))
        return self.responses.get(query, [])

    def fetch_text(self, item: RetrievedItem) -> str | None:
        return self.texts.get(item.title)
