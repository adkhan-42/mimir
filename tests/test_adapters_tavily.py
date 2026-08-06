import json
import subprocess
import sys
from datetime import date

import httpx
import pytest

from mimir import RetrievedItem, SearchFilters
from mimir.adapters.tavily import TavilyRetriever
from mimir.ports import Retriever

SEARCH_URL = "https://api.tavily.com/search"

HTML_FIXTURE = """<!DOCTYPE html>
<html>
<head><title>Example</title></head>
<body>
<article>
<h1>Example article</h1>
<p>Hello world. This is the extracted text.</p>
</article>
</body>
</html>"""


def _json_response(payload: dict) -> httpx.Response:
    return httpx.Response(200, json=payload)


def _retriever(handler, **kwargs) -> TavilyRetriever:
    client = httpx.Client(transport=httpx.MockTransport(handler))
    return TavilyRetriever(api_key="test-key", client=client, **kwargs)


def _item(url: str | None = "https://example.test/article") -> RetrievedItem:
    return RetrievedItem(
        title="Example",
        url=url,
        doi=None,
        snippet=None,
        full_text=None,
        source_type="web",
        published=None,
        provenance="tavily",
    )


def test_4_response_fixture_maps_to_retrieved_items():
    payload = {
        "query": "query",
        "results": [
            {
                "title": "Alpha result",
                "url": "https://example.test/alpha",
                "content": "Alpha snippet.",
                "published_date": "2025-09-12",
            },
            {
                "title": "Beta result",
                "url": "https://example.test/beta",
                "content": "Beta snippet.",
                "published_date": "2025-09-12T00:00:00.000000Z",
            },
            {
                "title": "Gamma result",
                "url": "https://example.test/gamma",
                "content": "Gamma snippet.",
            },
        ],
    }
    retriever = _retriever(lambda request: _json_response(payload))

    items = retriever.search("query", SearchFilters())

    assert len(items) == 3
    alpha, beta, gamma = items
    assert alpha.title == "Alpha result"
    assert alpha.url == "https://example.test/alpha"
    assert alpha.snippet == "Alpha snippet."
    assert alpha.full_text is None
    assert alpha.doi is None
    assert alpha.source_type == "web"
    assert alpha.authors == []
    assert alpha.provenance == "tavily"
    assert alpha.published == date(2025, 9, 12)
    assert beta.published == date(2025, 9, 12)
    assert gamma.published is None


def test_5_filters_map_into_request_body():
    captured: list[dict] = []

    def handler(request: httpx.Request) -> httpx.Response:
        captured.append(
            {
                "method": request.method,
                "url": str(request.url),
                "headers": dict(request.headers),
                "body": json.loads(request.content),
            }
        )
        return _json_response({"results": []})

    retriever = _retriever(handler)

    retriever.search(
        "query",
        SearchFilters(limit=7, year_min=2020, year_max=2024, hints={"topic": "news"}),
    )
    retriever.search(
        "query",
        SearchFilters(hints={"start_date": "2023-05-01", "max_results": 3}),
    )

    first, second = captured
    assert first["method"] == "POST"
    assert first["url"] == SEARCH_URL
    assert first["headers"]["authorization"] == "Bearer test-key"
    assert first["body"]["query"] == "query"
    assert first["body"]["search_depth"] == "basic"
    assert first["body"]["max_results"] == 7
    assert first["body"]["start_date"] == "2020-01-01"
    assert first["body"]["end_date"] == "2024-12-31"
    assert first["body"]["topic"] == "news"
    assert second["body"]["start_date"] == "2023-05-01"
    assert second["body"]["max_results"] == 3
    assert "end_date" not in second["body"]


def test_6_http_and_json_errors_raise():
    non_ok = _retriever(lambda request: httpx.Response(500, json={}))
    with pytest.raises(httpx.HTTPStatusError):
        non_ok.search("query", SearchFilters())

    def timeout_handler(request: httpx.Request) -> httpx.Response:
        raise httpx.ReadTimeout("timed out")

    timeouts = _retriever(timeout_handler)
    with pytest.raises(httpx.TimeoutException):
        timeouts.search("query", SearchFilters())

    malformed = _retriever(lambda request: httpx.Response(200, text="<html>not json</html>"))
    with pytest.raises(json.JSONDecodeError):
        malformed.search("query", SearchFilters())


def test_7_empty_results_return_empty_list():
    empty = _retriever(lambda request: _json_response({"results": []}))
    assert empty.search("query", SearchFilters()) == []

    no_results_key = _retriever(lambda request: _json_response({"query": "query"}))
    assert no_results_key.search("query", SearchFilters()) == []


def test_malformed_result_is_skipped_rest_survive():
    payload = {
        "query": "query",
        "results": [
            {"title": "", "url": "https://example.test/bad", "content": "Bad snippet."},
            {
                "title": "Good result",
                "url": "https://example.test/good",
                "content": "Good snippet.",
            },
        ],
    }
    retriever = _retriever(lambda request: _json_response(payload))

    items = retriever.search("query", SearchFilters())

    assert len(items) == 1
    assert items[0].title == "Good result"


def test_8_fetch_text_extracts_html_and_handles_failures():
    captured: dict = {}

    def html_handler(request: httpx.Request) -> httpx.Response:
        captured["user_agent"] = request.headers.get("user-agent")
        return httpx.Response(
            200,
            text=HTML_FIXTURE,
            headers={"content-type": "text/html; charset=utf-8"},
        )

    text = _retriever(html_handler).fetch_text(_item())
    assert text is not None
    assert "Hello world. This is the extracted text." in text
    assert captured["user_agent"].startswith("mimir/")

    blank = _retriever(
        lambda request: httpx.Response(
            200,
            text="<html><body><div></div></body></html>",
            headers={"content-type": "text/html"},
        )
    )
    assert blank.fetch_text(_item()) is None

    pdf = _retriever(
        lambda request: httpx.Response(
            200,
            text="%PDF-1.4",
            headers={"content-type": "application/pdf"},
        )
    )
    assert pdf.fetch_text(_item()) is None

    not_found = _retriever(
        lambda request: httpx.Response(
            404,
            text=HTML_FIXTURE,
            headers={"content-type": "text/html; charset=utf-8"},
        )
    )
    with pytest.raises(httpx.HTTPStatusError):
        not_found.fetch_text(_item())

    assert blank.fetch_text(_item(url=None)) is None

    long_html = "<html><body><article><p>" + "word " * 500 + "</p></article></body></html>"
    truncated = _retriever(
        lambda request: httpx.Response(
            200,
            text=long_html,
            headers={"content-type": "text/html"},
        ),
        max_text_chars=100,
    )
    result = truncated.fetch_text(_item())
    assert result is not None
    assert len(result) == 100
    assert result.startswith("word")


def test_default_client_follows_redirects(monkeypatch):
    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/article":
            return httpx.Response(302, headers={"location": "/final"})
        return httpx.Response(
            200,
            text=HTML_FIXTURE,
            headers={"content-type": "text/html"},
        )

    transport = httpx.MockTransport(handler)
    real_client = httpx.Client

    def default_client(*args, **kwargs):
        assert kwargs.get("follow_redirects") is True
        return real_client(*args, transport=transport, **kwargs)

    monkeypatch.setattr(httpx, "Client", default_client)
    retriever = TavilyRetriever(api_key="test-key")

    text = retriever.fetch_text(_item())
    assert text is not None
    assert "Hello world. This is the extracted text." in text


def test_9_conforms_to_retriever_protocol():
    assert isinstance(TavilyRetriever(api_key="test-key"), Retriever)


GUARD_SCRIPT = """
import sys
import mimir

forbidden = ("httpx", "trafilatura", "pydantic_ai", "mimir.adapters")
leaked = [name for name in forbidden if name in sys.modules]
if leaked:
    raise SystemExit(f"cli deps leaked into import mimir: {leaked}")
"""


def test_17_import_mimir_leaves_cli_deps_out_of_sys_modules():
    completed = subprocess.run(
        [sys.executable, "-c", GUARD_SCRIPT],
        capture_output=True,
        text=True,
    )
    assert completed.returncode == 0, completed.stderr
