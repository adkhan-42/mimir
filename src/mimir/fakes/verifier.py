from ..ports import VerdictModel
from ..text import normalize_text


class FakeVerifier:
    def __init__(
        self,
        verdicts: dict[str, VerdictModel] = {},
        name: str = "fake-verifier",
    ) -> None:
        self.verdicts = verdicts
        self.name = name

    def verify(self, claim: str, source_text: str) -> VerdictModel:
        if claim in self.verdicts:
            return self.verdicts[claim]
        if not normalize_text(source_text):
            raise ValueError("source_text must contain non-whitespace text")
        return VerdictModel(verdict="verified", evidence_quote=source_text[:200])
