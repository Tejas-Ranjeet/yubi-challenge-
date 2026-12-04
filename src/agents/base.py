"""Proposer protocol interface for autonomous portfolio agents."""

from __future__ import annotations

from typing import Protocol

from src.domain.models import Proposal
from src.domain.views import ClientReadOnlyView, MarketReadOnlyView


class Proposer(Protocol):
    """Interface for read-only portfolio agents proposing candidate trades."""

    @property
    def name(self) -> str:
        """Unique identifier for the agent recorded in audit entries."""
        ...

    def propose(
        self,
        client_view: ClientReadOnlyView,
        market_view: MarketReadOnlyView,
    ) -> list[Proposal]:
        """Generate candidate trade proposals from read-only snapshots."""
        ...
