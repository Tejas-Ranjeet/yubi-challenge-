"""Invariant I5: Cash never negative; no leverage; no short selling."""

from __future__ import annotations

from src.compliance.rules import RuleSetConfig
from src.domain.models import DecisionType, Position, ReasonCode, Side
from tests.conftest import build_gate_harness, make_bond, make_client, make_proposal


def test_I5_cash_never_negative_no_leverage_no_short_selling() -> None:
    """I5: Buys exceeding cash (including fee_bps) and sells exceeding holdings are rejected."""
    bond = make_bond("B1", dirty_price_paise=100_000, clean_price_paise=100_000)
    bonds = {"B1": bond}
    # 100_000 notional + 50 fee (5 bps) = 100_050 paise required. Give 100_049 -> 1 paisa short!
    client = make_client(
        "C1",
        cash_paise=100_049,
        max_issuer_weight_bps=10_000,
        max_sector_weight_bps=10_000,
        daily_turnover_cap_bps=10_000,
    )
    gate, ledger, _ = build_gate_harness([client], bonds, RuleSetConfig(fee_bps=5))

    d_buy_short = gate.process_proposal(
        make_proposal(proposal_id="P1", client_id="C1", bond_id="B1", side=Side.BUY, quantity=1),
        0,
        bonds,
    )
    assert d_buy_short.decision == DecisionType.REJECT
    assert d_buy_short.reason_code == ReasonCode.INSUFFICIENT_CASH

    d_sell_short = gate.process_proposal(
        make_proposal(proposal_id="P2", client_id="C1", bond_id="B1", side=Side.SELL, quantity=1),
        0,
        bonds,
    )
    assert d_sell_short.decision == DecisionType.REJECT
    assert d_sell_short.reason_code == ReasonCode.INSUFFICIENT_HOLDINGS

    # Partial holdings short-sell: holds 1 unit, tries to sell 2 -> INSUFFICIENT_HOLDINGS
    client_partial = make_client(
        "C2",
        cash_paise=100_000,
        max_issuer_weight_bps=10_000,
        max_sector_weight_bps=10_000,
        daily_turnover_cap_bps=10_000,
    )
    client_partial.positions["B1"] = Position("B1", quantity=1, cost_basis_paise=100_000)
    gate2, ledger2, _ = build_gate_harness([client_partial], bonds, RuleSetConfig(fee_bps=5))
    d_sell_over = gate2.process_proposal(
        make_proposal(proposal_id="P3", client_id="C2", bond_id="B1", side=Side.SELL, quantity=2),
        0,
        bonds,
    )
    assert d_sell_over.decision == DecisionType.REJECT
    assert d_sell_over.reason_code == ReasonCode.INSUFFICIENT_HOLDINGS
    assert ledger2.get_client_readonly_copy("C2").positions["B1"].quantity == 1

    snap = ledger.get_client_readonly_copy("C1")
    assert snap.cash_paise >= 0
    assert all(p.quantity >= 0 for p in snap.positions.values())
