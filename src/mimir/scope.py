from typing import Literal

from pydantic import Field, field_validator, model_validator

from .base import DocModelBase


class RecencyWindow(DocModelBase):
    year_min: int | None
    year_max: int | None

    @model_validator(mode="after")
    def _years_are_ordered(self) -> "RecencyWindow":
        if (
            self.year_min is not None
            and self.year_max is not None
            and self.year_min > self.year_max
        ):
            raise ValueError("year_min must not exceed year_max")
        return self


class ResearchScope(DocModelBase):
    topic: str = Field(min_length=1)
    sub_questions: list[str] = []
    recency_window: RecencyWindow | None = None
    retriever_hints: dict = {}
    depth: Literal["shallow", "standard", "deep"] = "standard"

    @field_validator("topic", mode="before")
    @classmethod
    def _strip_topic(cls, value: str) -> str:
        return value.strip() if isinstance(value, str) else value


class SearchFilters(DocModelBase):
    year_min: int | None = None
    year_max: int | None = None
    limit: int = Field(default=10, ge=1, le=50)
    hints: dict = {}

    @model_validator(mode="after")
    def _years_are_ordered(self) -> "SearchFilters":
        if (
            self.year_min is not None
            and self.year_max is not None
            and self.year_min > self.year_max
        ):
            raise ValueError("year_min must not exceed year_max")
        return self
