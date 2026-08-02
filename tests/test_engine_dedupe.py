from mimir import FakeRetriever, RetrievedItem
from mimir.engine.dedupe import dedupe


def item(
    title: str,
    *,
    doi: str | None = None,
    url: str | None = None,
    snippet: str | None = None,
    full_text: str | None = None,
    provenance: str = "one",
    authors: list[str] | None = None,
) -> RetrievedItem:
    return RetrievedItem(
        title=title,
        doi=doi,
        url=url,
        snippet=snippet,
        full_text=full_text,
        source_type="web",
        published=None,
        authors=authors or [],
        provenance=provenance,
        extra={},
    )


def test_dedupe_merges_doi_url_and_guarded_title_matches_and_keeps_best_text():
    first = FakeRetriever("one", {})
    second = FakeRetriever("two", {})
    result = dedupe(
        [
            (item("DOI first", doi="doi:10.1000/ABC", snippet="short"), first, {"sq_001"}),
            (
                item(
                    "DOI second",
                    doi="https://doi.org/10.1000/abc",
                    full_text="full evidence",
                    provenance="two",
                ),
                second,
                {"sq_001"},
            ),
            (item("URL first", url="HTTPS://WWW.Example.test/Path/"), first, {"sq_001"}),
            (item("URL second", url="example.test/path", provenance="two"), second, {"sq_001"}),
            (
                item("Same work!", authors=["Ada Lovelace", "Grace Hopper"]),
                first,
                {"sq_001"},
            ),
            (
                item("same work", provenance="two", authors=["Lovelace, Ada"]),
                second,
                {"sq_002"},
            ),
            (item("Metadata first", url="example.test/metadata"), first, {"sq_001"}),
            (
                item(
                    "Metadata second",
                    doi="10.1000/metadata",
                    url="example.test/metadata",
                    provenance="two",
                ),
                second,
                {"sq_001"},
            ),
            (item("Shared title", authors=["Ada Lovelace"]), first, {"sq_001"}),
            (item("Shared title", authors=["Grace Hopper"]), second, {"sq_001"}),
            (item("Missing authors"), first, {"sq_001"}),
            (item("Missing authors", provenance="two"), second, {"sq_001"}),
        ]
    )

    assert len(result.sources) == 8
    doi_source = result.sources[0]
    assert doi_source.doi == "10.1000/abc"
    assert doi_source.corroborating_retrievers == ["one", "two"]
    assert result.evidence[doi_source.id].text == "full evidence"
    assert result.evidence[doi_source.id].tier == "full"
    assert result.lineage[result.sources[2].id] == {"sq_001", "sq_002"}
    assert result.sources[3].doi == "10.1000/metadata"


def test_dedupe_preserves_retrieved_item_authors_on_merged_source_ref():
    retriever = FakeRetriever("one", {})

    result = dedupe(
        [
            (item("First", doi="10.1000/authors"), retriever, {"sq_001"}),
            (
                item(
                    "Second",
                    doi="10.1000/authors",
                    authors=["Ada Lovelace"],
                ),
                retriever,
                {"sq_001"},
            ),
        ]
    )

    assert result.sources[0].authors == ["Ada Lovelace"]
