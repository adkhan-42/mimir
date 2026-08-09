from ..items import RetrievedItem
from ..scope import SearchFilters


class FakeRetriever:
    def __init__(
        self,
        name: str,
        responses: dict[str, list[RetrievedItem]],
        texts: dict[str, str] = {},
        search_errors: dict[str, Exception] = {},
        fetch_errors: dict[str, Exception] = {},
    ) -> None:
        self.name = name
        self.responses = responses
        self.texts = texts
        self.search_errors = search_errors
        self.fetch_errors = fetch_errors
        self.calls: list[tuple[str, SearchFilters]] = []

    def search(self, query: str, filters: SearchFilters) -> list[RetrievedItem]:
        self.calls.append((query, filters))
        if query in self.search_errors:
            raise self.search_errors[query]
        return self.responses.get(query, [])

    def fetch_text(self, item: RetrievedItem) -> str | None:
        if item.title in self.fetch_errors:
            raise self.fetch_errors[item.title]
        return self.texts.get(item.title)
