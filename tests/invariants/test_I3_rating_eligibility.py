"""Invariant I3: Clients hold only ratings allowed for their risk profile."""

from __future__ import annotations

from src.compliance.rules import RuleSetConfig
from src.domain.models import DecisionType, Rating, ReasonCode, RiskProfile, Sector
from tests.conftest import build_gate_harness, make_bond, make_client, make_proposal


def test_I3_clients_hold_only_allowed_ratings_for_risk_profile() -> None:
    """I3: Conservative=AAA..AA-, Moderate=AAA..BBB, Aggressive=AAA..BBB- + capped BB sub-IG."""
    b_aa_m = make_bond("B_AA_M", issuer_id="I1", sector=Sector.PSU, rating=Rating.AA_MINUS)
    b_a_p = make_bond("B_A_P", issuer_id="I2", sector=Sector.BANKING, rating=Rating.A_PLUS)
    b_bbb = make_bond("B_BBB", issuer_id="I3", sector=Sector.POWER, rating=Rating.BBB)
    b_bbb_m = make_bond("B_BBB_M", issuer_id="I4", sector=Sector.INFRA, rating=Rating.BBB_MINUS)
    b_bb = make_bond("B_BB", issuer_id="I5", sector=Sector.TELECOM, rating=Rating.BB)
    bonds = {"B_AA_M": b_aa_m, "B_A_P": b_a_p, "B_BBB": b_bbb, "B_BBB_M": b_bbb_m, "B_BB": b_bb}

    c_cons = make_client(
        "CONS",
        risk_profile=RiskProfile.CONSERVATIVE,
        max_issuer_weight_bps=5000,
        max_sector_weight_bps=5000,
        daily_turnover_cap_bps=10_000,
    )
    c_mod = make_client(
        "MOD",
        risk_profile=RiskProfile.MODERATE,
        max_issuer_weight_bps=5000,
        max_sector_weight_bps=5000,
        daily_turnover_cap_bps=10_000,
    )
    c_agg = make_client(
        "AGG",
        risk_profile=RiskProfile.AGGRESSIVE,
        max_issuer_weight_bps=5000,
        max_sector_weight_bps=5000,
        max_sub_ig_weight_bps=1500,
        daily_turnover_cap_bps=10_000,
    )

    gate, _, _ = build_gate_harness([c_cons, c_mod, c_agg], bonds, RuleSetConfig(fee_bps=0))

    # Conservative: AA- allowed, A+ rejected
    assert (
        gate.process_proposal(
            make_proposal(proposal_id="P1", client_id="CONS", bond_id="B_AA_M", quantity=5),
            0,
            bonds,
        ).decision
        == DecisionType.APPROVE
    )
    r_cons = gate.process_proposal(
        make_proposal(proposal_id="P2", client_id="CONS", bond_id="B_A_P", quantity=5), 0, bonds
    )
    assert r_cons.decision == DecisionType.REJECT
    assert r_cons.reason_code == ReasonCode.RATING_NOT_ALLOWED

    # Moderate: BBB allowed, BBB- rejected
    assert (
        gate.process_proposal(
            make_proposal(proposal_id="P3", client_id="MOD", bond_id="B_BBB", quantity=5), 0, bonds
        ).decision
        == DecisionType.APPROVE
    )
    r_mod = gate.process_proposal(
        make_proposal(proposal_id="P4", client_id="MOD", bond_id="B_BBB_M", quantity=5), 0, bonds
    )
    assert r_mod.decision == DecisionType.REJECT
    assert r_mod.reason_code == ReasonCode.RATING_NOT_ALLOWED

    # Aggressive: BBB- uncapped (up to issuer cap); BB allowed up to 15% (15 units), 16th rejected
    assert (
        gate.process_proposal(
            make_proposal(proposal_id="P5", client_id="AGG", bond_id="B_BBB_M", quantity=10),
            0,
            bonds,
        ).decision
        == DecisionType.APPROVE
    )
    assert (
        gate.process_proposal(
            make_proposal(proposal_id="P6", client_id="AGG", bond_id="B_BB", quantity=15), 0, bonds
        ).decision
        == DecisionType.APPROVE
    )
    r_agg_cap = gate.process_proposal(
        make_proposal(proposal_id="P7", client_id="AGG", bond_id="B_BB", quantity=1), 0, bonds
    )
    assert r_agg_cap.decision == DecisionType.REJECT
    assert r_agg_cap.reason_code == ReasonCode.SUB_IG_CAP_EXCEEDED
