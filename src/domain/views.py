"""Immutable read-only snapshots exposed to agents and monitors."""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from decimal import Decimal
from types import MappingProxyType

from src.domain.models import (
    Bond,
    BondStatus,
    ClientAccount,
    ComplianceState,
    DayCountConvention,
    Rating,
    RiskProfile,
    Sector,
)


@dataclass(frozen=True)
class BondReadOnlyView:
    """Frozen view of a bond instrument safe to pass to untrusted agents."""

    bond_id: str
    issuer_id: str
    sector: Sector
    rating: Rating
    coupon_bps: int
    coupon_freq: int
    maturity_day: int
    par_value_paise: int
    day_count: DayCountConvention
    is_illiquid: bool
    liquidity_cost_bps: int
    daily_volume_limit: int
    remaining_daily_volume: int
    clean_price_paise: int | None
    accrued_interest_paise: int
    dirty_price_paise: int | None
    ytm_bps: Decimal | None
    modified_duration: Decimal
    status: BondStatus
    globally_restricted: bool


@dataclass(frozen=True)
class ClientReadOnlyView:
    """Frozen snapshot of client state exposed to proposers (no write access)."""

    client_id: str
    risk_profile: RiskProfile
    max_issuer_weight_bps: int
    max_sector_weight_bps: int
    max_sub_ig_weight_bps: int
    daily_turnover_cap_bps: int
    restricted_bonds: frozenset[str]
    cash_paise: int
    nav_paise: int
    start_of_day_nav_paise: int
    daily_turnover_used_paise: int
    positions: Mapping[str, int]
    compliance_state: ComplianceState
    buy_frozen: bool


@dataclass(frozen=True)
class MarketReadOnlyView:
    """Frozen snapshot of the current trading day's market state."""

    day: int
    base_rate_bps: Decimal
    bonds: Mapping[str, BondReadOnlyView]


def build_client_view(
    client: ClientAccount,
    nav_paise: int,
    start_of_day_nav_paise: int,
    daily_turnover_used_paise: int,
) -> ClientReadOnlyView:
    """Construct an immutable ClientReadOnlyView from internal account state."""
    frozen_positions = MappingProxyType(
        {bid: pos.quantity for bid, pos in client.positions.items() if pos.quantity > 0}
    )
    return ClientReadOnlyView(
        client_id=client.client_id,
        risk_profile=client.risk_profile,
        max_issuer_weight_bps=client.max_issuer_weight_bps,
        max_sector_weight_bps=client.max_sector_weight_bps,
        max_sub_ig_weight_bps=client.max_sub_ig_weight_bps,
        daily_turnover_cap_bps=client.daily_turnover_cap_bps,
        restricted_bonds=client.restricted_bonds,
        cash_paise=client.cash_paise,
        nav_paise=nav_paise,
        start_of_day_nav_paise=start_of_day_nav_paise,
        daily_turnover_used_paise=daily_turnover_used_paise,
        positions=frozen_positions,
        compliance_state=client.compliance_state,
        buy_frozen=client.buy_frozen,
    )


def build_market_view(
    day: int,
    base_rate_bps: Decimal,
    bonds: Mapping[str, Bond],
    daily_volume_used: Mapping[str, int],
) -> MarketReadOnlyView:
    """Construct an immutable MarketReadOnlyView from simulator bond objects."""
    frozen_bonds = {
        bid: BondReadOnlyView(
            bond_id=bond.bond_id,
            issuer_id=bond.issuer_id,
            sector=bond.sector,
            rating=bond.rating,
            coupon_bps=bond.coupon_bps,
            coupon_freq=bond.coupon_freq,
            maturity_day=bond.maturity_day,
            par_value_paise=bond.par_value_paise,
            day_count=bond.day_count,
            is_illiquid=bond.is_illiquid,
            liquidity_cost_bps=bond.liquidity_cost_bps,
            daily_volume_limit=bond.daily_volume_limit,
            remaining_daily_volume=max(0, bond.daily_volume_limit - daily_volume_used.get(bid, 0)),
            clean_price_paise=bond.clean_price_paise,
            accrued_interest_paise=bond.accrued_interest_paise,
            dirty_price_paise=bond.dirty_price_paise,
            ytm_bps=bond.ytm_bps,
            modified_duration=bond.modified_duration,
            status=bond.status,
            globally_restricted=bond.globally_restricted,
        )
        for bid, bond in bonds.items()
    }
    return MarketReadOnlyView(
        day=day,
        base_rate_bps=base_rate_bps,
        bonds=MappingProxyType(frozen_bonds),
    )
