import re
import unicodedata


def normalize_text(s: str) -> str:
    return re.sub(r"\s+", " ", unicodedata.normalize("NFKC", s).casefold()).strip()


def quote_contained(quote: str, source_text: str) -> bool:
    return normalize_text(quote) in normalize_text(source_text)
