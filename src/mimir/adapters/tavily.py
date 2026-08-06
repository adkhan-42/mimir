"""Tavily web retriever — a thin httpx client over the Tavily search API.

Search is a single POST to https://api.tavily.com/search with Bearer auth;
page text is fetched with a GET and extracted locally via trafilatura.

All HTTP, parse, and extraction errors propagate: the engine catches
retriever exceptions fail-soft per call (phase-2 rule), so a failed search
or fetch simply drops that call from the loop. No retries, no backoff.
"""

from datetime import date, datetime
from importlib import metadata

import httpx
import trafilatura

from ..items import RetrievedItem
from ..scope import SearchFilters

_SEARCH_URL = "https://api.tavily.com/search"
_FETCH_TIMEOUT_SECONDS = 20.0


def _user_agent() -> str:
    try:
        version = metadata.version("mimir")
    except metadata.PackageNotFoundError:
        version = "unknown"
    return f"mimir/{version}"


def _parse_published(value: object) -> date | None:
    if not isinstance(value, str):
        return None
    try:
        return datetime.fromisoformat(value.strip()).date()
    except ValueError:
        return None


class TavilyRetriever:
    name = "tavily"

    def __init__(
        self,
        api_key: str,
        *,
        client: httpx.Client | None = None,
        search_depth: str = "basic",
        max_text_chars: int = 20_000,
    ) -> None:
        self.api_key = api_key
        self.search_depth = search_depth
        self.max_text_chars = max_text_chars
        self._client = (
            client if client is not None else httpx.Client(timeout=30.0, follow_redirects=True)
        )

    def search(self, query: str, filters: SearchFilters) -> list[RetrievedItem]:
        response = self._client.post(
            _SEARCH_URL,
            headers={"Authorization": f"Bearer {self.api_key}"},
            json=self._build_body(query, filters),
        )
        response.raise_for_status()
        results = response.json().get("results", [])
        items: list[RetrievedItem] = []
        for result in results:
            try:
                items.append(self._to_item(result))
            except Exception:
                continue  # drop a malformed result, keep the rest of the batch
        return items

    def fetch_text(self, item: RetrievedItem) -> str | None:
        if item.url is None:
            return None
        response = self._client.get(
            item.url,
            headers={"User-Agent": _user_agent()},
            timeout=_FETCH_TIMEOUT_SECONDS,
        )
        response.raise_for_status()
        content_type = response.headers.get("content-type", "")
        if "html" not in content_type.lower():
            return None
        extracted = trafilatura.extract(response.text)
        if not extracted or not extracted.strip():
            return None
        return extracted[: self.max_text_chars]

    def _build_body(self, query: str, filters: SearchFilters) -> dict[str, object]:
        body: dict[str, object] = {
            "query": query,
            "search_depth": self.search_depth,
            "max_results": filters.limit,
        }
        if filters.year_min is not None:
            body["start_date"] = f"{filters.year_min:04d}-01-01"
        if filters.year_max is not None:
            body["end_date"] = f"{filters.year_max:04d}-12-31"
        body.update(filters.hints)  # documented keys win over derived values
        return body

    def _to_item(self, result: dict[str, object]) -> RetrievedItem:
        return RetrievedItem(
            title=result.get("title", ""),
            url=result.get("url"),
            snippet=result.get("content"),
            full_text=None,
            doi=None,
            source_type="web",
            published=_parse_published(result.get("published_date")),
            authors=[],
            provenance=self.name,
        )
