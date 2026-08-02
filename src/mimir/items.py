from datetime import date
from typing import Literal

from pydantic import Field

from .base import DocModelBase


class RetrievedItem(DocModelBase):
    title: str = Field(min_length=1)
    url: str | None
    doi: str | None
    snippet: str | None
    full_text: str | None
    source_type: str = Field(min_length=1)
    published: date | None
    authors: list[str] = []
    provenance: str = Field(min_length=1)
    extra: dict = {}


class SourceRef(DocModelBase):
    id: str = Field(min_length=1)
    title: str = Field(min_length=1)
    url: str | None
    doi: str | None
    source_type: str
    published: date | None
    authors: list[str] = []
    corroborating_retrievers: list[str] = []
    text_tier: Literal["full", "snippet", "none"]
