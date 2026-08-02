from mimir import normalize_text, quote_contained


def test_normalize_text_nfkc_casefolds_and_collapses_whitespace():
    assert normalize_text("  ＭＩＭＩＲ\n\tResearch  ") == "mimir research"


def test_quote_contained_matches_exact_text():
    assert quote_contained("Mimir researches", "Mimir researches topics.")


def test_quote_contained_normalizes_case_whitespace_and_nfkc_unicode():
    assert quote_contained("ｍｉｍｉｒ   researches", "ＭＩＭＩＲ\nresearches topics.")


def test_quote_contained_does_not_treat_curly_and_straight_quotes_as_equivalent_under_nfkc():
    assert not quote_contained('"mimir"', "“Mimir” researches topics.")


def test_quote_contained_rejects_absent_empty_and_whitespace_only_quotes():
    assert not quote_contained("missing", "Mimir researches topics.")
    assert not quote_contained("", "Mimir researches topics.")
    assert not quote_contained(" \n\t ", "Mimir researches topics.")
