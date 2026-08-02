from mimir import RetrievedItem, SourceRef


def test_item_models_accept_valid_values():
    item = RetrievedItem(
        title="Item",
        url=None,
        doi=None,
        snippet=None,
        full_text=None,
        source_type="web",
        published=None,
        provenance="fake",
    )
    source = SourceRef(
        id="source-1",
        title="Item",
        url=None,
        doi=None,
        source_type="web",
        published=None,
        text_tier="none",
    )
    assert item.extra == {}
    assert source.authors == []
