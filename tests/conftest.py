"""Shared test fixtures and clean domain factory helpers."""

from __future__ import annotations

from decimal import Decimal

from src.compliance.gate import ComplianceGate
from src.compliance.rules import RuleSetConfig
from src.domain.models import (
    Bond,
    BondStatus,
    ClientAccount,
    DayCountConvention,
    Proposal,
    Rating,
    RiskProfile,
    Sector,
    Side,
)
from src.ledger.audit import AuditLog
from src.ledger.ledger import Ledger


def make_bond(
    bond_id: str = "BOND_01",
    *,
    issuer_id: str = "ISSUER_01",
    sector: Sector = Sector.BANKING,
    rating: Rating = Rating.AAA,
    coupon_bps: int = 750,
    coupon_freq: int = 2,
    issue_day: int = 0,
    maturity_day: int = 756,
    par_value_paise: int = 100_000,
    day_count: DayCountConvention = DayCountConvention.ACT_365,
    is_illiquid: bool = False,
    liquidity_cost_bps: int = 10,
    daily_volume_limit: int = 10_000,
    clean_price_paise: int | None = 100_000,
    accrued_interest_paise: int = 0,
    dirty_price_paise: int | None = 100_000,
    ytm_bps: Decimal | None = Decimal("750"),
    modified_duration: Decimal = Decimal("2.5"),
    status: BondStatus = BondStatus.ACTIVE,
    globally_restricted: bool = False,
) -> Bond:
    """Create a deterministic corporate bond instance for tests."""
    return Bond(
        bond_id=bond_id,
        issuer_id=issuer_id,
        sector=sector,
        rating=rating,
        coupon_bps=coupon_bps,
        coupon_freq=coupon_freq,
        issue_day=issue_day,
        maturity_day=maturity_day,
        par_value_paise=par_value_paise,
        day_count=day_count,
        is_illiquid=is_illiquid,
        liquidity_cost_bps=liquidity_cost_bps,
        daily_volume_limit=daily_volume_limit,
        clean_price_paise=clean_price_paise,
        accrued_interest_paise=accrued_interest_paise,
        dirty_price_paise=dirty_price_paise,
        ytm_bps=ytm_bps,
        modified_duration=modified_duration,
        status=status,
        globally_restricted=globally_restricted,
    )


def make_client(
    client_id: str = "CLIENT_01",
    *,
    risk_profile: RiskProfile = RiskProfile.MODERATE,
    max_issuer_weight_bps: int = 2000,
    max_sector_weight_bps: int = 4000,
    max_sub_ig_weight_bps: int = 1500,
    daily_turnover_cap_bps: int = 5000,
    restricted_bonds: frozenset[str] = frozenset(),
    cash_paise: int = 10_000_000,
) -> ClientAccount:
    """Create a clean client account instance for tests."""
    return ClientAccount(
        client_id=client_id,
        risk_profile=risk_profile,
        max_issuer_weight_bps=max_issuer_weight_bps,
        max_sector_weight_bps=max_sector_weight_bps,
        max_sub_ig_weight_bps=max_sub_ig_weight_bps,
        daily_turnover_cap_bps=daily_turnover_cap_bps,
        restricted_bonds=restricted_bonds,
        cash_paise=cash_paise,
        initial_cash_paise=cash_paise,
    )


def make_proposal(
    *,
    proposal_id: str = "P1",
    agent_name: str = "test_agent",
    client_id: str = "CLIENT_01",
    bond_id: str = "BOND_01",
    side: Side = Side.BUY,
    quantity: int = 1,
    is_cure: bool = False,
) -> Proposal:
    """Create an immutable trade proposal."""
    return Proposal(
        proposal_id=proposal_id,
        agent_name=agent_name,
        client_id=client_id,
        bond_id=bond_id,
        side=side,
        quantity=quantity,
        rationale="test",
        is_cure=is_cure,
    )


def build_gate_harness(
    clients: list[ClientAccount],
    bonds: dict[str, Bond],
    rule_set: RuleSetConfig | None = None,
    day: int = 0,
) -> tuple[ComplianceGate, Ledger, AuditLog]:
    """Wire AuditLog + write-isolated Ledger + ComplianceGate and open trading day."""
    audit = AuditLog()
    ledger, token = Ledger.create_with_gate_token(clients, audit)
    cfg = rule_set if rule_set is not None else RuleSetConfig()
    gate = ComplianceGate(ledger, token, cfg)
    gate.begin_trading_day(day, bonds)
    return gate, ledger, audit
