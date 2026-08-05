from .base import DocModelBase


class Budget(DocModelBase):
    """Per-run guard on iterations and LLM/retriever call counts.

    ``None`` fields mean unlimited. When a ``Budget`` is supplied it overrides the
    depth defaults entirely; when omitted, ``max_iterations`` comes from the scope's
    depth (shallow 1, standard 3, deep 6) and call budgets default unlimited.
    """

    max_iterations: int | None = None
    max_llm_calls: int | None = None
    max_retriever_calls: int | None = None
