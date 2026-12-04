"""Invariant I2: No executed trade leaves any client above max sector weight."""

from __future__ import annotations

from src.compliance.rules import RuleSetConfig
from src.domain.models import DecisionType, ReasonCode, Sector
from src.domain.money import within_bps_cap
from tests.conftest import build_gate_harness, make_bond, make_client, make_proposal


def test_I2_no_executed_trade_exceeds_max_sector_weight() -> None:
    """I2: Distinct issuers sharing a sector cannot cumulatively exceed max_sector_weight_bps."""
    b1 = make_bond(
        "B1",
        issuer_id="ISS_1",
        sector=Sector.NBFC,
        dirty_price_paise=100_000,
        clean_price_paise=100_000,
    )
    b2 = make_bond(
        "B2",
        issuer_id="ISS_2",
        sector=Sector.NBFC,
        dirty_price_paise=100_000,
        clean_price_paise=100_000,
    )
    bonds = {"B1": b1, "B2": b2}
    client = make_client(
        "C1",
        max_issuer_weight_bps=2500,
        max_sector_weight_bps=3000,
        daily_turnover_cap_bps=10_000,
        cash_paise=10_000_000,
    )
    gate, ledger, _ = build_gate_harness([client], bonds, RuleSetConfig(fee_bps=0))

    assert (
        gate.process_proposal(
            make_proposal(proposal_id="P1", client_id="C1", bond_id="B1", quantity=20), 0, bonds
        ).decision
        == DecisionType.APPROVE
    )
    assert (
        gate.process_proposal(
            make_proposal(proposal_id="P2", client_id="C1", bond_id="B2", quantity=10), 0, bonds
        ).decision
        == DecisionType.APPROVE
    )

    d_over = gate.process_proposal(
        make_proposal(proposal_id="P3", client_id="C1", bond_id="B2", quantity=1), 0, bonds
    )
    assert d_over.decision == DecisionType.REJECT
    assert d_over.reason_code == ReasonCode.MAX_SECTOR_WEIGHT_EXCEEDED

    snap = ledger.get_client_readonly_copy("C1")
    nbfc_exposure = sum(
        pos.quantity * (bonds[bid].dirty_price_paise or 0)
        for bid, pos in snap.positions.items()
        if bonds[bid].sector == Sector.NBFC
    )
    nav = snap.cash_paise + sum(
        pos.quantity * (bonds[bid].dirty_price_paise or 0) for bid, pos in snap.positions.items()
    )
    assert within_bps_cap(nbfc_exposure, nav, snap.max_sector_weight_bps)
