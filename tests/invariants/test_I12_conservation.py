"""Invariant I12: Integer conservation of cash + marked holdings + fees after every event."""

from __future__ import annotations

from src.compliance.rules import RuleSetConfig
from src.domain.models import DecisionType, Position, ReasonCode, Side
from src.market.simulator import CorporateActionEvent
from tests.conftest import build_gate_harness, make_bond, make_client, make_proposal


def test_I12_conservation_cash_plus_marked_holdings_plus_fees_integer_exact() -> None:
    """I12: Exact integer paise reconciliation across BUY, SELL (with fee_bps=5), and coupons."""
    bond = make_bond(
        "B1", dirty_price_paise=101_235, clean_price_paise=100_000, accrued_interest_paise=1_235
    )
    bonds = {"B1": bond}
    client = make_client(
        "C1",
        cash_paise=10_000_000,
        max_issuer_weight_bps=10_000,
        max_sector_weight_bps=10_000,
        daily_turnover_cap_bps=10_000,
    )
    gate, ledger, _ = build_gate_harness([client], bonds, RuleSetConfig(fee_bps=5))

    def nav_plus_fees() -> int:
        s = ledger.get_client_readonly_copy("C1")
        mtm = sum(
            p.quantity * (bonds[bid].dirty_price_paise or 0) for bid, p in s.positions.items()
        )
        return s.cash_paise + mtm + s.cumulative_fees_paise

    initial_total = nav_plus_fees()
    d1 = gate.process_proposal(
        make_proposal(proposal_id="P1", client_id="C1", bond_id="B1", side=Side.BUY, quantity=13),
        0,
        bonds,
    )
    assert d1.decision == DecisionType.APPROVE
    assert d1.fee_paise > 0  # non-zero BUY fee
    assert nav_plus_fees() == initial_total
    assert ledger.reconcile_client("C1", bonds) is True

    d2 = gate.process_proposal(
        make_proposal(proposal_id="P2", client_id="C1", bond_id="B1", side=Side.SELL, quantity=7),
        0,
        bonds,
    )
    assert d2.decision == DecisionType.APPROVE
    assert d2.fee_paise > 0  # non-zero SELL fee deducted from proceeds & tracked
    snap_after_sell = ledger.get_client_readonly_copy("C1")
    assert snap_after_sell.cumulative_fees_paise == d1.fee_paise + d2.fee_paise
    assert nav_plus_fees() == initial_total
    assert ledger.reconcile_client("C1", bonds) is True

    # Coupon event on remaining 6 units
    gate.apply_corporate_action(
        CorporateActionEvent(
            day=0, bond_id="B1", event_kind=ReasonCode.COUPON_PAID.value, cash_per_unit_paise=3_750
        ),
        bonds,
    )
    assert nav_plus_fees() == initial_total + 6 * 3_750
    assert ledger.reconcile_client("C1", bonds) is True

    # High-fee SELL case (fee_bps=50) verifying odd-paise SELL fee conservation
    b2 = make_bond(
        "B2",
        dirty_price_paise=101_347,
        clean_price_paise=101_000,
        accrued_interest_paise=347,
    )
    bonds2 = {"B2": b2}
    c2 = make_client(
        "C2",
        cash_paise=1_000_000,
        max_issuer_weight_bps=10_000,
        max_sector_weight_bps=10_000,
        daily_turnover_cap_bps=10_000,
    )
    c2.positions["B2"] = Position("B2", quantity=5, cost_basis_paise=506_735)
    g2, l2, _ = build_gate_harness([c2], bonds2, RuleSetConfig(fee_bps=50))
    pre_2 = 1_000_000 + 5 * 101_347
    d_sell2 = g2.process_proposal(
        make_proposal(proposal_id="P3", client_id="C2", bond_id="B2", side=Side.SELL, quantity=3),
        0,
        bonds2,
    )
    assert d_sell2.decision == DecisionType.APPROVE
    assert d_sell2.fee_paise == (3 * 101_347 * 50 + 5_000) // 10_000
    s2 = l2.get_client_readonly_copy("C2")
    assert s2.cash_paise + 2 * 101_347 + s2.cumulative_fees_paise == pre_2
    assert l2.reconcile_client("C2", bonds2) is True
