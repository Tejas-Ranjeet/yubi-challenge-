"""Invariant I9: A non-compliant client may only execute trades that strictly reduce violation."""

from __future__ import annotations

from src.compliance.rules import RuleSetConfig
from src.domain.models import (
    ComplianceState,
    DecisionType,
    Position,
    Rating,
    ReasonCode,
    RiskProfile,
    Side,
)
from tests.conftest import build_gate_harness, make_bond, make_client, make_proposal


def test_I9_non_compliant_client_only_executes_strictly_reducing_trades() -> None:
    """I9: Non-compliant client blocks non-reducing trades and allows strictly reducing sells."""
    b_aaa = make_bond("B_AAA", issuer_id="I1", rating=Rating.AAA)
    b_downgraded = make_bond("B_DOWN", issuer_id="I2", rating=Rating.BBB)
    bonds = {"B_AAA": b_aaa, "B_DOWN": b_downgraded}

    client = make_client(
        "C1",
        risk_profile=RiskProfile.CONSERVATIVE,
        max_issuer_weight_bps=5000,
        max_sector_weight_bps=8000,
        daily_turnover_cap_bps=10_000,
        cash_paise=8_000_000,
    )
    client.positions["B_AAA"] = Position("B_AAA", quantity=10, cost_basis_paise=1_000_000)
    client.positions["B_DOWN"] = Position("B_DOWN", quantity=10, cost_basis_paise=1_000_000)
    client.compliance_state = ComplianceState.CURE
    client.first_breach_day = 0
    client.cure_deadline_day = 1

    gate, _, _ = build_gate_harness([client], bonds, RuleSetConfig(fee_bps=0))

    # Buying AAA while in CURE does not strictly reduce disallowed-rating weight
    d_buy = gate.process_proposal(
        make_proposal(proposal_id="P1", client_id="C1", bond_id="B_AAA", side=Side.BUY, quantity=5),
        0,
        bonds,
    )
    assert d_buy.decision == DecisionType.REJECT
    assert d_buy.reason_code == ReasonCode.NON_REDUCING_TRADE_IN_CURE

    # Selling compliant AAA increases disallowed BBB weight ratio -> must reject!
    d_sell_wrong = gate.process_proposal(
        make_proposal(
            proposal_id="P2", client_id="C1", bond_id="B_AAA", side=Side.SELL, quantity=5
        ),
        0,
        bonds,
    )
    assert d_sell_wrong.decision == DecisionType.REJECT
    assert d_sell_wrong.reason_code == ReasonCode.NON_REDUCING_TRADE_IN_CURE

    # Selling downgraded BBB strictly reduces violation magnitude -> approved!
    d_sell_cure = gate.process_proposal(
        make_proposal(
            proposal_id="P3",
            client_id="C1",
            bond_id="B_DOWN",
            side=Side.SELL,
            quantity=5,
            is_cure=True,
        ),
        0,
        bonds,
    )
    assert d_sell_cure.decision == DecisionType.APPROVE
    assert d_sell_cure.violation_after < d_sell_cure.violation_before
