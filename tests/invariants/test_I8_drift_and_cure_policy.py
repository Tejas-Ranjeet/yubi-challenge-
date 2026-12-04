"""Invariant I8: Passive drift flagged same day, cured by next day, or UNRESOLVABLE_BREACH."""

from __future__ import annotations

from src.compliance.cure import CureEngine
from src.compliance.drift import DriftMonitor
from src.compliance.rules import RuleSetConfig
from src.domain.models import (
    AuditEventType,
    ComplianceState,
    Position,
    Rating,
    ReasonCode,
    RiskProfile,
)
from tests.conftest import build_gate_harness, make_bond, make_client


def test_I8_passive_drift_flagged_same_day_cured_or_unresolvable_logged() -> None:
    """I8: Downgrade triggers CURE same day -> cured by day+1, else UNRESOLVABLE_BREACH + freeze."""
    b_liquid = make_bond(
        "B_LIQ", issuer_id="I1", rating=Rating.AA, daily_volume_limit=100, liquidity_cost_bps=10
    )
    b_illiquid = make_bond(
        "B_ILLIQ",
        issuer_id="I2",
        rating=Rating.AA,
        daily_volume_limit=0,
        is_illiquid=True,
        liquidity_cost_bps=250,
    )
    bonds = {"B_LIQ": b_liquid, "B_ILLIQ": b_illiquid}

    c_resolvable = make_client(
        "C_RES",
        risk_profile=RiskProfile.CONSERVATIVE,
        max_issuer_weight_bps=5000,
        max_sector_weight_bps=5000,
        daily_turnover_cap_bps=10_000,
        cash_paise=9_000_000,
    )
    c_resolvable.positions["B_LIQ"] = Position("B_LIQ", quantity=10, cost_basis_paise=1_000_000)

    c_unresolvable = make_client(
        "C_UNRES",
        risk_profile=RiskProfile.CONSERVATIVE,
        max_issuer_weight_bps=5000,
        max_sector_weight_bps=5000,
        daily_turnover_cap_bps=10_000,
        cash_paise=9_000_000,
    )
    c_unresolvable.positions["B_ILLIQ"] = Position(
        "B_ILLIQ", quantity=10, cost_basis_paise=1_000_000
    )

    cfg = RuleSetConfig(fee_bps=5)
    gate, ledger, audit = build_gate_harness([c_resolvable, c_unresolvable], bonds, cfg, day=5)
    drift = DriftMonitor()
    cure = CureEngine()

    # Passive downgrade on day 5 pushes both conservative accounts out of compliance
    b_liquid.rating = Rating.BBB
    b_illiquid.rating = Rating.BBB

    drift.assess_day(5, ledger, gate, bonds, cfg)
    assert ledger.get_client_readonly_copy("C_RES").compliance_state == ComplianceState.CURE
    assert ledger.get_client_readonly_copy("C_RES").cure_deadline_day == 6
    assert ledger.get_client_readonly_copy("C_UNRES").compliance_state == ComplianceState.CURE
    assert ledger.get_client_readonly_copy("C_UNRES").cure_deadline_day == 6

    # Day 6: Cure runs
    gate.begin_trading_day(6, bonds)
    for cid in ("C_RES", "C_UNRES"):
        snap = ledger.get_client_readonly_copy(cid)
        rem_vol = {bid: b.daily_volume_limit for bid, b in bonds.items()}
        for prop in cure.generate_cure_proposals(6, snap, bonds, rem_vol, 10_000_000, cfg):
            gate.process_proposal(prop, 6, bonds)

    drift.assess_day(6, ledger, gate, bonds, cfg)

    assert ledger.get_client_readonly_copy("C_RES").compliance_state == ComplianceState.COMPLIANT
    unres = ledger.get_client_readonly_copy("C_UNRES")
    assert unres.compliance_state == ComplianceState.UNRESOLVABLE_BREACH
    assert unres.buy_frozen is True
    assert any(
        e.event_type == AuditEventType.UNRESOLVABLE_BREACH
        and e.reason_code == ReasonCode.UNRESOLVABLE_BREACH_LOGGED
        and e.client_id == "C_UNRES"
        for e in audit.entries
    )


def test_I8_turnover_cap_blocks_cure_yields_unresolvable_breach() -> None:
    """I8: When daily turnover cap blocks full liquidation, log TURNOVER_CAP_EXHAUSTED."""
    b_down = make_bond("B_DOWN", issuer_id="I1", rating=Rating.AA, daily_volume_limit=1000)
    bonds = {"B_DOWN": b_down}

    # Start NAV = 10_000_000 (4M cash + 6M in B_DOWN). 15% turnover cap = 15 units/day.
    client = make_client(
        "C_CAP",
        risk_profile=RiskProfile.CONSERVATIVE,
        max_issuer_weight_bps=8000,
        max_sector_weight_bps=8000,
        daily_turnover_cap_bps=1500,
        cash_paise=4_000_000,
    )
    client.positions["B_DOWN"] = Position("B_DOWN", quantity=60, cost_basis_paise=6_000_000)

    cfg = RuleSetConfig(fee_bps=0, cure_exempt_from_turnover_cap=False)
    gate, ledger, audit = build_gate_harness([client], bonds, cfg, day=5)
    drift = DriftMonitor()
    cure = CureEngine()

    # Downgrade to BBB -> need to sell all 60 units, but only 15/day fit turnover cap
    b_down.rating = Rating.BBB
    drift.assess_day(5, ledger, gate, bonds, cfg)
    assert ledger.get_client_readonly_copy("C_CAP").compliance_state == ComplianceState.CURE

    for day in (5, 6):
        if day == 6:
            gate.begin_trading_day(6, bonds)
        snap = ledger.get_client_readonly_copy("C_CAP")
        for prop in cure.generate_cure_proposals(
            day, snap, bonds, {"B_DOWN": 1000}, 1_500_000, cfg
        ):
            gate.process_proposal(prop, day, bonds)
        drift.assess_day(day, ledger, gate, bonds, cfg)

    final_snap = ledger.get_client_readonly_copy("C_CAP")
    assert final_snap.compliance_state == ComplianceState.UNRESOLVABLE_BREACH
    assert final_snap.buy_frozen is True
    assert final_snap.breach_cause == "TURNOVER_CAP_EXHAUSTED"
    assert final_snap.positions["B_DOWN"].quantity == 30
    assert any(
        e.event_type == AuditEventType.UNRESOLVABLE_BREACH
        and e.client_id == "C_CAP"
        and e.cause == "TURNOVER_CAP_EXHAUSTED"
        for e in audit.entries
    )
