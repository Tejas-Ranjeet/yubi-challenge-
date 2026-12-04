"""Unit tests verifying deterministic rule evaluation order (R0 -> R6) and reason codes."""

from __future__ import annotations

from src.compliance.rules import RuleSetConfig
from src.domain.models import (
    BondStatus,
    ComplianceState,
    DecisionType,
    Position,
    Rating,
    ReasonCode,
    RiskProfile,
    Sector,
    Side,
)
from tests.conftest import build_gate_harness, make_bond, make_client, make_proposal


def test_rule_priority_and_reason_codes() -> None:
    """Verify deterministic rule precedence R0 -> R1 -> R2 -> R3 -> R4 -> R5 -> R6."""
    # Bond triggers multiple lower-priority violations simultaneously so we can assert
    # that higher-priority rules always take precedence and emit deterministic reason codes.
    b_multi = make_bond(
        "B_MULTI",
        issuer_id="I1",
        sector=Sector.BANKING,
        rating=Rating.BB,
        globally_restricted=True,
        daily_volume_limit=1,
        dirty_price_paise=100_000,
        clean_price_paise=100_000,
        status=BondStatus.DEFAULTED,
    )
    b_ok = make_bond(
        "B_OK",
        issuer_id="I2",
        sector=Sector.POWER,
        rating=Rating.AAA,
        daily_volume_limit=100,
        dirty_price_paise=100_000,
        clean_price_paise=100_000,
    )
    b_down = make_bond(
        "B_DOWN",
        issuer_id="I3",
        sector=Sector.PSU,
        rating=Rating.BBB,
        daily_volume_limit=100,
        dirty_price_paise=100_000,
        clean_price_paise=100_000,
    )
    bonds = {"B_MULTI": b_multi, "B_OK": b_ok, "B_DOWN": b_down}

    client = make_client(
        "C1",
        risk_profile=RiskProfile.CONSERVATIVE,
        max_issuer_weight_bps=1000,
        max_sector_weight_bps=2000,
        daily_turnover_cap_bps=1000,
        cash_paise=50_000,
    )
    client.positions["B_DOWN"] = Position("B_DOWN", quantity=10, cost_basis_paise=1_000_000)
    client.compliance_state = ComplianceState.CURE
    client.buy_frozen = True

    gate, _, _ = build_gate_harness([client], bonds, RuleSetConfig(fee_bps=5))

    # R0 beats everything: defaulted bond with invalid qty<=0 hits INVALID_QUANTITY first
    r_qty = gate.process_proposal(
        make_proposal(proposal_id="P1", client_id="C1", bond_id="B_MULTI", quantity=0), 0, bonds
    )
    assert r_qty.decision == DecisionType.REJECT
    assert r_qty.reason_code == ReasonCode.INVALID_QUANTITY

    # R0 active/defaulted beats R1 (restricted)
    r_def = gate.process_proposal(
        make_proposal(proposal_id="P2", client_id="C1", bond_id="B_MULTI", quantity=2), 0, bonds
    )
    assert r_def.reason_code == ReasonCode.BOND_DEFAULTED

    # Make bond ACTIVE -> R1 (RESTRICTED_INSTRUMENT) beats R2 (cash), R3 (liq/turn), R4 (rating)
    b_multi.status = BondStatus.ACTIVE
    r_rest = gate.process_proposal(
        make_proposal(proposal_id="P3", client_id="C1", bond_id="B_MULTI", quantity=2), 0, bonds
    )
    assert r_rest.reason_code == ReasonCode.RESTRICTED_INSTRUMENT

    # Unrestrict -> R2 (INSUFFICIENT_CASH) beats R3, R4, R5, R6
    b_multi.globally_restricted = False
    r_cash = gate.process_proposal(
        make_proposal(proposal_id="P4", client_id="C1", bond_id="B_MULTI", quantity=2), 0, bonds
    )
    assert r_cash.reason_code == ReasonCode.INSUFFICIENT_CASH

    # Add cash -> R3 (EXCEEDS_INSTRUMENT_LIQUIDITY) beats R4, R5, R6
    client_rich = make_client(
        "C_RICH",
        risk_profile=RiskProfile.CONSERVATIVE,
        max_issuer_weight_bps=1000,
        max_sector_weight_bps=1000,
        daily_turnover_cap_bps=1000,
        cash_paise=10_000_000,
    )
    client_rich.positions["B_DOWN"] = Position("B_DOWN", quantity=10, cost_basis_paise=1_000_000)
    client_rich.compliance_state = ComplianceState.CURE
    client_rich.buy_frozen = True
    g2, _, _ = build_gate_harness([client_rich], bonds, RuleSetConfig(fee_bps=0))

    r_liq = g2.process_proposal(
        make_proposal(proposal_id="P5", client_id="C_RICH", bond_id="B_MULTI", quantity=2), 0, bonds
    )
    assert r_liq.reason_code == ReasonCode.EXCEEDS_INSTRUMENT_LIQUIDITY

    # Fit inside liquidity -> R3 turnover cap (12 > 11 units max) beats R4, R5, R6
    b_multi.daily_volume_limit = 50
    r_turn = g2.process_proposal(
        make_proposal(proposal_id="P6", client_id="C_RICH", bond_id="B_MULTI", quantity=12),
        0,
        bonds,
    )
    assert r_turn.reason_code == ReasonCode.EXCEEDS_TURNOVER_CAP

    # Within turnover cap (2 units) -> R4 RATING_NOT_ALLOWED beats R5/R6
    r_rat3 = g2.process_proposal(
        make_proposal(proposal_id="P8", client_id="C_RICH", bond_id="B_MULTI", quantity=2), 0, bonds
    )
    assert r_rat3.reason_code == ReasonCode.RATING_NOT_ALLOWED

    # Rating OK, but exceeds issuer cap -> R5 beats R6
    b_ok_over = make_bond("B_OK_OVER", issuer_id="I4", sector=Sector.TELECOM, rating=Rating.AAA)
    bonds2 = {**bonds, "B_OK_OVER": b_ok_over}
    c_r5 = make_client(
        "C_R5",
        risk_profile=RiskProfile.CONSERVATIVE,
        max_issuer_weight_bps=1000,
        max_sector_weight_bps=5000,
        daily_turnover_cap_bps=5000,
        cash_paise=10_000_000,
    )
    c_r5.positions["B_DOWN"] = Position("B_DOWN", quantity=10, cost_basis_paise=1_000_000)
    c_r5.compliance_state = ComplianceState.CURE
    c_r5.buy_frozen = True
    g4, _, _ = build_gate_harness([c_r5], bonds2, RuleSetConfig(fee_bps=0))
    r_iss = g4.process_proposal(
        make_proposal(proposal_id="P9", client_id="C_R5", bond_id="B_OK_OVER", quantity=12),
        0,
        bonds2,
    )
    assert r_iss.reason_code == ReasonCode.MAX_ISSUER_WEIGHT_EXCEEDED

    # Passes R0..R5 -> hits R6 CLIENT_BUY_FROZEN
    r_frozen = g4.process_proposal(
        make_proposal(proposal_id="P10", client_id="C_R5", bond_id="B_OK_OVER", quantity=1),
        0,
        bonds2,
    )
    assert r_frozen.reason_code == ReasonCode.CLIENT_BUY_FROZEN

    # R2b: SELL with insufficient holdings beats R3 (liquidity) and R6 (non-reducing)
    r_short = g4.process_proposal(
        make_proposal(
            proposal_id="P11",
            client_id="C_R5",
            bond_id="B_OK_OVER",
            side=Side.SELL,
            quantity=100,
        ),
        0,
        bonds2,
    )
    assert r_short.reason_code == ReasonCode.INSUFFICIENT_HOLDINGS

    # R5b: Sector cap violation beats R6 when issuer cap is roomy and buy_frozen=True
    b_sec = make_bond("B_SEC", issuer_id="I_NEW", sector=Sector.PSU, rating=Rating.AAA)
    bonds3 = {**bonds2, "B_SEC": b_sec}
    c_sec = make_client(
        "C_SEC",
        risk_profile=RiskProfile.CONSERVATIVE,
        max_issuer_weight_bps=5000,
        max_sector_weight_bps=1500,
        daily_turnover_cap_bps=5000,
        cash_paise=10_000_000,
    )
    c_sec.positions["B_DOWN"] = Position("B_DOWN", quantity=10, cost_basis_paise=1_000_000)
    c_sec.compliance_state = ComplianceState.CURE
    c_sec.buy_frozen = True
    g5, _, _ = build_gate_harness([c_sec], bonds3, RuleSetConfig(fee_bps=0))
    r_sec = g5.process_proposal(
        make_proposal(proposal_id="P12", client_id="C_SEC", bond_id="B_SEC", quantity=10),
        0,
        bonds3,
    )
    assert r_sec.reason_code == ReasonCode.MAX_SECTOR_WEIGHT_EXCEEDED

    # R6_cure: Non-frozen client in CURE attempting non-reducing BUY hits NON_REDUCING_TRADE_IN_CURE
    c_cure = make_client(
        "C_CURE",
        risk_profile=RiskProfile.CONSERVATIVE,
        max_issuer_weight_bps=5000,
        max_sector_weight_bps=5000,
        daily_turnover_cap_bps=5000,
        cash_paise=10_000_000,
    )
    c_cure.positions["B_DOWN"] = Position("B_DOWN", quantity=10, cost_basis_paise=1_000_000)
    c_cure.compliance_state = ComplianceState.CURE
    c_cure.buy_frozen = False
    g6, _, _ = build_gate_harness([c_cure], bonds3, RuleSetConfig(fee_bps=0))
    r_cure = g6.process_proposal(
        make_proposal(proposal_id="P13", client_id="C_CURE", bond_id="B_OK_OVER", quantity=1),
        0,
        bonds3,
    )
    assert r_cure.reason_code == ReasonCode.NON_REDUCING_TRADE_IN_CURE
