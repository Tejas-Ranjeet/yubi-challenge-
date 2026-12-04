"""Optional LLM proposer stub (disabled by default; no API key required)."""

from __future__ import annotations

from src.domain.models import Proposal
from src.domain.views import ClientReadOnlyView, MarketReadOnlyView


class LLMProposer:
    """Optional external LLM proposer behind the Proposer interface (off by default)."""

    def __init__(self, enabled: bool = False, api_key: str | None = None) -> None:
        self._enabled = enabled
        self._api_key = api_key

    @property
    def name(self) -> str:
        return "llm_optional"

    def propose(
        self, client_view: ClientReadOnlyView, market_view: MarketReadOnlyView
    ) -> list[Proposal]:
        if not self._enabled or not self._api_key:
            return []
        return []
