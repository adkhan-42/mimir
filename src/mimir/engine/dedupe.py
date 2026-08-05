import re
from collections.abc import Iterable
from dataclasses import dataclass
from typing import Literal

from ..items import RetrievedItem, SourceRef
from ..ports import Retriever

_AUTHOR_OVERLAP_MIN = 0.6


@dataclass
class EvidenceText:
    text: str
    tier: Literal["full", "snippet", "none"]
    item: RetrievedItem
    retriever: Retriever


@dataclass
class DedupeResult:
    sources: list[SourceRef]
    evidence: dict[str, EvidenceText]
    lineage: dict[str, set[str]]


@dataclass
class _MergedItem:
    source_id: str
    item: RetrievedItem
    evidence: EvidenceText
    retrievers: list[str]
    lineage: set[str]


def _surname_key(name: str) -> str:
    name = name.strip()
    surname = name.split(",")[0] if "," in name else (name.split()[-1] if name.split() else "")
    return re.sub(r"[^a-z]", "", surname.lower())


def _distinct(values: Iterable[str]) -> list[str]:
    return list(dict.fromkeys(values))


def _authors(item: RetrievedItem) -> list[str]:
    return item.authors


def author_overlap(a: list[str], b: list[str]) -> float | None:
    left = {key for key in (_surname_key(name) for name in a) if key}
    right = {key for key in (_surname_key(name) for name in b) if key}
    if not left or not right:
        return None
    return len(left & right) / min(len(left), len(right))


def normalize_doi(doi: str | None) -> str | None:
    if not doi:
        return None
    return doi.strip().lower().removeprefix("https://doi.org/").removeprefix("doi:")


def normalize_url(url: str | None) -> str | None:
    if not url:
        return None
    normalized = re.sub(r"^[a-z][a-z0-9+.-]*://", "", url.strip().lower())
    normalized = normalized.removeprefix("www.").rstrip("/")
    return normalized or None


def _title_key(title: str) -> str:
    return re.sub(r"[^a-z0-9]", "", title.lower())


def same_work(left: RetrievedItem, right: RetrievedItem) -> bool:
    left_doi = normalize_doi(left.doi)
    right_doi = normalize_doi(right.doi)
    if left_doi and right_doi:
        return left_doi == right_doi
    if _title_key(left.title) != _title_key(right.title):
        return False
    overlap = author_overlap(_authors(left), _authors(right))
    return overlap is not None and overlap >= _AUTHOR_OVERLAP_MIN


def _evidence(item: RetrievedItem, retriever: Retriever) -> EvidenceText:
    if item.full_text:
        return EvidenceText(item.full_text, "full", item, retriever)
    if item.snippet:
        return EvidenceText(item.snippet, "snippet", item, retriever)
    return EvidenceText("", "none", item, retriever)


def _merge_metadata(existing: RetrievedItem, candidate: RetrievedItem) -> RetrievedItem:
    primary, secondary = (
        (candidate, existing) if not existing.doi and candidate.doi else (existing, candidate)
    )
    updates = {
        field: getattr(primary, field) or getattr(secondary, field)
        for field in ("title", "url", "doi", "source_type", "published", "authors")
    }
    updates["extra"] = {**secondary.extra, **primary.extra}
    return primary.model_copy(update=updates)


def _merge(
    existing: _MergedItem, candidate: RetrievedItem, retriever: Retriever, lineage: set[str]
) -> None:
    candidate_evidence = _evidence(candidate, retriever)
    existing.item = _merge_metadata(existing.item, candidate)
    if {"none": 0, "snippet": 1, "full": 2}[candidate_evidence.tier] > {
        "none": 0,
        "snippet": 1,
        "full": 2,
    }[existing.evidence.tier]:
        existing.evidence.text = candidate_evidence.text
        existing.evidence.tier = candidate_evidence.tier
    existing.retrievers = _distinct([*existing.retrievers, candidate.provenance])
    existing.lineage.update(lineage)


class Deduper:
    """Stateful incremental dedupe: merged records survive across ``add`` calls.

    Newly created sources receive the next ``src_NNN`` ids in creation order and
    existing ids never change. Cross-iteration merges union ``corroborating_retrievers``
    and lineage and may upgrade an existing source's evidence tier.
    """

    def __init__(self) -> None:
        self._records: list[_MergedItem] = []

    def add(self, items: Iterable[tuple[RetrievedItem, Retriever, set[str]]]) -> list[str]:
        """Merge a batch into the existing source set; return newly created ids."""
        new_ids: list[str] = []
        for item, retriever, lineage in items:
            candidate = item.model_copy(update={"doi": normalize_doi(item.doi)})
            doi = candidate.doi
            url = normalize_url(candidate.url)
            match = self._find_match(candidate, doi, url)
            if match is None:
                source_id = f"src_{len(self._records) + 1:03d}"
                self._records.append(
                    _MergedItem(
                        source_id=source_id,
                        item=candidate,
                        evidence=_evidence(candidate, retriever),
                        retrievers=[candidate.provenance],
                        lineage=set(lineage),
                    )
                )
                new_ids.append(source_id)
            else:
                _merge(match, candidate, retriever, lineage)
        return new_ids

    def _find_match(
        self, candidate: RetrievedItem, doi: str | None, url: str | None
    ) -> _MergedItem | None:
        if doi:
            match = next(
                (record for record in self._records if record.item.doi == doi),
                None,
            )
            if match is not None:
                return match
        if url:
            match = next(
                (
                    record
                    for record in self._records
                    if normalize_url(record.item.url) == url
                    and not (doi and record.item.doi and doi != record.item.doi)
                ),
                None,
            )
            if match is not None:
                return match
        return next(
            (
                record
                for record in self._records
                if not (doi and record.item.doi and doi != record.item.doi)
                and same_work(record.item, candidate)
            ),
            None,
        )

    def result(self) -> DedupeResult:
        sources: list[SourceRef] = []
        evidence: dict[str, EvidenceText] = {}
        lineage: dict[str, set[str]] = {}
        for record in self._records:
            sources.append(
                SourceRef(
                    id=record.source_id,
                    title=record.item.title,
                    url=record.item.url,
                    doi=record.item.doi,
                    source_type=record.item.source_type,
                    published=record.item.published,
                    authors=record.item.authors,
                    corroborating_retrievers=record.retrievers,
                    text_tier=record.evidence.tier,
                )
            )
            evidence[record.source_id] = record.evidence
            lineage[record.source_id] = record.lineage
        return DedupeResult(sources=sources, evidence=evidence, lineage=lineage)


def dedupe(items: list[tuple[RetrievedItem, Retriever, set[str]]]) -> DedupeResult:
    """Merge retrieved items while retaining evidence and query lineage for the pipeline."""
    deduper = Deduper()
    deduper.add(items)
    return deduper.result()
