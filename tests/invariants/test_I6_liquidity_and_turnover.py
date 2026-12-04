"""Invariant I6: No trade exceeds instrument liquidity or client daily turnover cap."""

from __future__ import annotations

from src.compliance.rules import RuleSetConfig
from src.domain.models import DecisionType, Position, ReasonCode, Side
from tests.conftest import build_gate_harness, make_bond, make_client, make_proposal


def test_I6_no_trade_exceeds_liquidity_or_turnover_cap() -> None:
    """I6: Enforces cumulative bond volume and client daily turnover (including cures)."""
    b_liq = make_bond(
        "B_LIQ",
        issuer_id="I1",
        daily_volume_limit=10,
        dirty_price_paise=100_000,
        clean_price_paise=100_000,
    )
    b_deep = make_bond(
        "B_DEEP",
        issuer_id="I2",
        daily_volume_limit=1000,
        dirty_price_paise=100_000,
        clean_price_paise=100_000,
    )
    bonds = {"B_LIQ": b_liq, "B_DEEP": b_deep}

    c1 = make_client(
        "C1",
        max_issuer_weight_bps=10_000,
        max_sector_weight_bps=10_000,
        daily_turnover_cap_bps=2500,
        cash_paise=10_000_000,
    )
    c2 = make_client(
        "C2",
        max_issuer_weight_bps=10_000,
        max_sector_weight_bps=10_000,
        daily_turnover_cap_bps=10_000,
        cash_paise=10_000_000,
    )
    # Give C1 40 units of B_DEEP to also test cure vs turnover cap
    # (start NAV = 14_000_000, 25% cap = 3_500_000 = 35 units)
    c1.positions["B_DEEP"] = Position(bond_id="B_DEEP", quantity=40, cost_basis_paise=4_000_000)
    c1.max_issuer_weight_bps = 2000  # C1 starts over issuer cap in CURE-eligible state
    gate, _, _ = build_gate_harness(
        [c1, c2], bonds, RuleSetConfig(fee_bps=0, cure_exempt_from_turnover_cap=False)
    )

    # C2 uses 7 of 10 daily liquidity on B_LIQ; C1 tries 4 -> exceeds 10
    assert (
        gate.process_proposal(
            make_proposal(proposal_id="P1", client_id="C2", bond_id="B_LIQ", quantity=7), 0, bonds
        ).decision
        == DecisionType.APPROVE
    )
    d_liq_over = gate.process_proposal(
        make_proposal(proposal_id="P2", client_id="C1", bond_id="B_LIQ", quantity=4), 0, bonds
    )
    assert d_liq_over.decision == DecisionType.REJECT
    assert d_liq_over.reason_code == ReasonCode.EXCEEDS_INSTRUMENT_LIQUIDITY

    # C1 cure sell of 36 units (3_600_000 > 3_500_000 cap) must be blocked by turnover cap
    d_turn_over = gate.process_proposal(
        make_proposal(
            proposal_id="P3",
            client_id="C1",
            bond_id="B_DEEP",
            side=Side.SELL,
            quantity=36,
            is_cure=True,
        ),
        0,
        bonds,
    )
    assert d_turn_over.decision == DecisionType.REJECT
    assert d_turn_over.reason_code == ReasonCode.EXCEEDS_TURNOVER_CAP
