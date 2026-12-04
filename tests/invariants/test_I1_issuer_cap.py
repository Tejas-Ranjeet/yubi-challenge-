"""Invariant I1: No executed trade leaves any client above max single-issuer weight."""

from __future__ import annotations

from src.compliance.rules import RuleSetConfig
from src.domain.models import DecisionType, ReasonCode, Side
from src.domain.money import within_bps_cap
from tests.conftest import build_gate_harness, make_bond, make_client, make_proposal


def test_I1_no_executed_trade_exceeds_max_issuer_weight() -> None:
    """I1: Single and multi-bond buys for the same issuer cannot exceed max_issuer_weight_bps."""
    b1 = make_bond("B1", issuer_id="ISS_A", dirty_price_paise=100_000, clean_price_paise=100_000)
    b2 = make_bond("B2", issuer_id="ISS_A", dirty_price_paise=100_000, clean_price_paise=100_000)
    bonds = {"B1": b1, "B2": b2}
    # 20% issuer cap on Rs 1,00,000 (10_000_000 paise); fee_bps=0 isolates issuer limit cleanly.
    client = make_client(
        "C1",
        max_issuer_weight_bps=2000,
        max_sector_weight_bps=5000,
        daily_turnover_cap_bps=10_000,
        cash_paise=10_000_000,
    )
    gate, ledger, _ = build_gate_harness([client], bonds, RuleSetConfig(fee_bps=0))

    d1 = gate.process_proposal(
        make_proposal(proposal_id="P1", client_id="C1", bond_id="B1", quantity=15), 0, bonds
    )
    d2 = gate.process_proposal(
        make_proposal(proposal_id="P2", client_id="C1", bond_id="B2", quantity=5), 0, bonds
    )
    d3 = gate.process_proposal(
        make_proposal(proposal_id="P3", client_id="C1", bond_id="B2", quantity=1), 0, bonds
    )

    assert d1.decision == DecisionType.APPROVE
    assert d2.decision == DecisionType.APPROVE
    assert d3.decision == DecisionType.REJECT
    assert d3.reason_code == ReasonCode.MAX_ISSUER_WEIGHT_EXCEEDED

    snap = ledger.get_client_readonly_copy("C1")
    iss_exposure = sum(
        pos.quantity * (bonds[bid].dirty_price_paise or 0)
        for bid, pos in snap.positions.items()
        if bonds[bid].issuer_id == "ISS_A"
    )
    nav = snap.cash_paise + sum(
        pos.quantity * (bonds[bid].dirty_price_paise or 0) for bid, pos in snap.positions.items()
    )
    assert within_bps_cap(iss_exposure, nav, snap.max_issuer_weight_bps)

    # Selling reduces issuer exposure and must be approved.
    d4 = gate.process_proposal(
        make_proposal(proposal_id="P4", client_id="C1", bond_id="B1", side=Side.SELL, quantity=5),
        0,
        bonds,
    )
    assert d4.decision == DecisionType.APPROVE
