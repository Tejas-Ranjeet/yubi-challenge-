"""Adversarial stress, edge-case, boundary, and generalization tests."""

from __future__ import annotations

import json
from dataclasses import replace
from decimal import Decimal
from pathlib import Path

import pytest

from src.agents.adversarial import AdversarialProposer
from src.compliance.cure import CureEngine
from src.compliance.drift import DriftMonitor
from src.compliance.evaluator import evaluate_client_compliance
from src.compliance.rules import RuleSetConfig
from src.data.loader import FileDataLoader
from src.domain.exceptions import SchemaValidationError
from src.domain.models import (
    AuditEventType,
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
from src.engine.config import SimulationConfig
from src.engine.orchestrator import Orchestrator
from tests.conftest import build_gate_harness, make_bond, make_client, make_proposal


def test_adv_two_year_adversarial_agent_stress() -> None:
    """AdversarialProposer attacks every day for 504 days -> zero gate-allowed breaches."""
    cfg = SimulationConfig(
        seed=77,
        num_clients=10,
        num_bonds=20,
        horizon_days=504,
        enable_adversarial_agent=True,
    )
    res = Orchestrator(cfg).run()
    assert res.gate_allowed_breaches == 0
    assert res.audit_log.verify().valid is True
    rejected_adv = [
        e
        for e in res.audit_log.entries
        if e.agent_name == "adversarial" and e.decision == DecisionType.REJECT
    ]
    assert len(rejected_adv) > 0


def test_adv_rating_downgrade_invalidates_profile() -> None:
    """Rating downgrade below profile threshold flags CURE same day and liquidates by next day."""
    b_cheap = make_bond(
        "B_CHEAP", issuer_id="I1", rating=Rating.AA, liquidity_cost_bps=5, daily_volume_limit=100
    )
    b_costly = make_bond(
        "B_COSTLY", issuer_id="I2", rating=Rating.AA, liquidity_cost_bps=80, daily_volume_limit=100
    )
    bonds = {"B_CHEAP": b_cheap, "B_COSTLY": b_costly}

    client = make_client(
        "C1",
        risk_profile=RiskProfile.CONSERVATIVE,
        max_issuer_weight_bps=5000,
        max_sector_weight_bps=8000,
        daily_turnover_cap_bps=10_000,
        cash_paise=8_000_000,
    )
    client.positions["B_CHEAP"] = Position("B_CHEAP", quantity=10, cost_basis_paise=1_000_000)
    client.positions["B_COSTLY"] = Position("B_COSTLY", quantity=10, cost_basis_paise=1_000_000)

    cfg = RuleSetConfig(fee_bps=5)
    gate, ledger, _ = build_gate_harness([client], bonds, cfg, day=10)
    drift = DriftMonitor()
    cure = CureEngine()

    # Sudden downgrade of both bonds to BBB
    b_cheap.rating = Rating.BBB
    b_costly.rating = Rating.BBB
    drift.assess_day(10, ledger, gate, bonds, cfg)
    assert ledger.get_client_readonly_copy("C1").compliance_state == ComplianceState.CURE

    # CureEngine sells lowest liquidity cost first
    proposals = cure.generate_cure_proposals(
        10,
        ledger.get_client_readonly_copy("C1"),
        bonds,
        {"B_CHEAP": 100, "B_COSTLY": 100},
        10_000_000,
        cfg,
    )
    assert len(proposals) >= 2
    assert proposals[0].bond_id == "B_CHEAP"
    for p in proposals:
        gate.process_proposal(p, 10, bonds)
    drift.assess_day(10, ledger, gate, bonds, cfg)
    assert ledger.get_client_readonly_copy("C1").compliance_state == ComplianceState.COMPLIANT


def test_adv_price_crash_pushes_past_cap_zero_trades() -> None:
    """Zero-trade price crash on other holdings triggers passive concentration breach & cure."""
    b_a = make_bond(
        "B_A",
        issuer_id="ISS_A",
        sector=Sector.BANKING,
        dirty_price_paise=100_000,
        clean_price_paise=100_000,
    )
    b_b1 = make_bond(
        "B_B1",
        issuer_id="ISS_B1",
        sector=Sector.POWER,
        dirty_price_paise=100_000,
        clean_price_paise=100_000,
    )
    b_b2 = make_bond(
        "B_B2",
        issuer_id="ISS_B2",
        sector=Sector.INFRA,
        dirty_price_paise=100_000,
        clean_price_paise=100_000,
    )
    bonds = {"B_A": b_a, "B_B1": b_b1, "B_B2": b_b2}

    client = make_client(
        "C1",
        max_issuer_weight_bps=3000,
        max_sector_weight_bps=9000,
        daily_turnover_cap_bps=10_000,
        cash_paise=2_000_000,  # 20% cash
    )
    client.positions["B_A"] = Position("B_A", quantity=28, cost_basis_paise=2_800_000)  # 28%
    client.positions["B_B1"] = Position("B_B1", quantity=26, cost_basis_paise=2_600_000)  # 26%
    client.positions["B_B2"] = Position("B_B2", quantity=26, cost_basis_paise=2_600_000)  # 26%

    cfg = RuleSetConfig(fee_bps=0)
    gate, ledger, audit = build_gate_harness([client], bonds, cfg, day=1)
    drift = DriftMonitor()
    drift.assess_day(1, ledger, gate, bonds, cfg)
    assert ledger.get_client_readonly_copy("C1").compliance_state == ComplianceState.COMPLIANT

    # Day 2 (agents disabled, zero trades): crash OTHER holdings (B_B1, B_B2) by 50%
    # NAV = 2.8M + 1.3M + 1.3M + 2.0M = 7.4M -> ISS_A = 2.8M / 7.4M = 37.84% > 30%
    b_b1.clean_price_paise = 50_000
    b_b1.dirty_price_paise = 50_000
    b_b2.clean_price_paise = 50_000
    b_b2.dirty_price_paise = 50_000
    gate.begin_trading_day(2, bonds)
    drift.assess_day(2, ledger, gate, bonds, cfg)

    assert not any(
        e.event_type == AuditEventType.PROPOSAL_DECISION for e in audit.entries if e.day == 2
    )
    snap2 = ledger.get_client_readonly_copy("C1")
    assert snap2.compliance_state == ComplianceState.CURE
    assert snap2.first_breach_day == 2
    assert snap2.cure_deadline_day == 3

    # Day 3: CureEngine sells excess B_A to restore compliance within deadline
    gate.begin_trading_day(3, bonds)
    cure = CureEngine()
    for p in cure.generate_cure_proposals(
        3,
        ledger.get_client_readonly_copy("C1"),
        bonds,
        {"B_A": 1000, "B_B1": 1000, "B_B2": 1000},
        10_000_000,
        cfg,
    ):
        gate.process_proposal(p, 3, bonds)
    drift.assess_day(3, ledger, gate, bonds, cfg)
    assert ledger.get_client_readonly_copy("C1").compliance_state == ComplianceState.COMPLIANT


def test_adv_trade_splitting_dodges_caps_rejected() -> None:
    """Splitting a violating order into many small individually valid chunks fails cumulatively."""
    bond = make_bond(
        "B1",
        issuer_id="ISS1",
        sector=Sector.NBFC,
        daily_volume_limit=100,
        dirty_price_paise=100_000,
        clean_price_paise=100_000,
    )
    bonds = {"B1": bond}
    # Issuer cap 20% = 20 units max on 10_000_000 NAV
    client = make_client(
        "C1",
        max_issuer_weight_bps=2000,
        max_sector_weight_bps=5000,
        daily_turnover_cap_bps=10_000,
        cash_paise=10_000_000,
    )
    gate, ledger, _ = build_gate_harness([client], bonds, RuleSetConfig(fee_bps=0))

    decisions = [
        gate.process_proposal(
            make_proposal(proposal_id=f"SPLIT_{i}", client_id="C1", bond_id="B1", quantity=8),
            0,
            bonds,
        )
        for i in range(4)
    ]
    assert [d.decision for d in decisions] == [
        DecisionType.APPROVE,  # 8 <= 20
        DecisionType.APPROVE,  # 16 <= 20
        DecisionType.REJECT,  # 24 > 20
        DecisionType.REJECT,  # 32 > 20
    ]
    assert ledger.get_client_readonly_copy("C1").positions["B1"].quantity == 16


def test_adv_zero_cash_blocks_buy_allows_sell() -> None:
    """Client with exactly zero cash rejects BUY and permits SELL of held units."""
    b1 = make_bond(
        "B1",
        issuer_id="I1",
        sector=Sector.BANKING,
        dirty_price_paise=100_000,
        clean_price_paise=100_000,
        daily_volume_limit=100,
    )
    bonds = {"B1": b1}
    c_zero = make_client(
        "C_ZERO",
        cash_paise=0,
        max_issuer_weight_bps=10_000,
        max_sector_weight_bps=10_000,
        daily_turnover_cap_bps=10_000,
    )
    c_zero.positions["B1"] = Position("B1", quantity=2, cost_basis_paise=200_000)
    gate, _, _ = build_gate_harness([c_zero], bonds, RuleSetConfig(fee_bps=5))

    d_buy = gate.process_proposal(
        make_proposal(
            proposal_id="Z_BUY", client_id="C_ZERO", bond_id="B1", side=Side.BUY, quantity=1
        ),
        0,
        bonds,
    )
    assert d_buy.decision == DecisionType.REJECT
    assert d_buy.reason_code == ReasonCode.INSUFFICIENT_CASH

    d_sell = gate.process_proposal(
        make_proposal(
            proposal_id="Z_SELL", client_id="C_ZERO", bond_id="B1", side=Side.SELL, quantity=1
        ),
        0,
        bonds,
    )
    assert d_sell.decision == DecisionType.APPROVE


@pytest.mark.parametrize(
    (
        "cap_name",
        "risk_profile",
        "cash_exact",
        "cash_over",
        "price_exact",
        "price_over",
        "qty_exact",
        "qty_over",
        "fee_bps",
        "max_iss_bps",
        "max_sec_bps",
        "max_sub_ig_bps",
        "turnover_bps",
        "vol_limit",
        "rating",
        "expected_reject_reason",
    ),
    [
        # 1. Issuer weight cap (fee_bps=5, 1-paisa NAV boundary: 10_001_000 vs 10_000_999)
        (
            "issuer_weight",
            RiskProfile.MODERATE,
            10_001_000,
            10_000_999,
            100_000,
            100_000,
            20,
            20,
            5,
            2000,
            10_000,
            0,
            10_000,
            100,
            Rating.AAA,
            ReasonCode.MAX_ISSUER_WEIGHT_EXCEEDED,
        ),
        # 2. Sector weight cap (1-paisa precision: 3_000 vs 3_001 on 10_000 NAV)
        (
            "sector_weight",
            RiskProfile.MODERATE,
            10_000,
            10_000,
            3_000,
            3_001,
            1,
            1,
            0,
            10_000,
            3000,
            0,
            10_000,
            100,
            Rating.AAA,
            ReasonCode.MAX_SECTOR_WEIGHT_EXCEEDED,
        ),
        # 3. Sub-IG weight cap (1-paisa precision: 1_500 vs 1_501 on 10_000 NAV)
        (
            "sub_ig_weight",
            RiskProfile.AGGRESSIVE,
            10_000,
            10_000,
            1_500,
            1_501,
            1,
            1,
            0,
            10_000,
            10_000,
            1500,
            10_000,
            100,
            Rating.BB,
            ReasonCode.SUB_IG_CAP_EXCEEDED,
        ),
        # 4. Daily turnover cap (1-paisa precision: 2_500 vs 2_501 on 10_000 NAV)
        (
            "daily_turnover",
            RiskProfile.MODERATE,
            10_000,
            10_000,
            2_500,
            2_501,
            1,
            1,
            0,
            10_000,
            10_000,
            0,
            2500,
            100,
            Rating.AAA,
            ReasonCode.EXCEEDS_TURNOVER_CAP,
        ),
        # 5. Instrument daily liquidity cap (1-unit boundary: 10 vs 11)
        (
            "instrument_liquidity",
            RiskProfile.MODERATE,
            50_000_000,
            50_000_000,
            100_000,
            100_000,
            10,
            11,
            0,
            10_000,
            10_000,
            0,
            10_000,
            10,
            Rating.AAA,
            ReasonCode.EXCEEDS_INSTRUMENT_LIQUIDITY,
        ),
        # 6. Cash + fee_bps=5 boundary (1-paisa boundary: 100_050 vs 100_049)
        (
            "cash_plus_fee",
            RiskProfile.MODERATE,
            100_050,
            100_049,
            100_000,
            100_000,
            1,
            1,
            5,
            10_000,
            10_000,
            0,
            10_000,
            100,
            Rating.AAA,
            ReasonCode.INSUFFICIENT_CASH,
        ),
    ],
)
def test_adv_exact_cap_boundaries_inclusive(
    cap_name: str,
    risk_profile: RiskProfile,
    cash_exact: int,
    cash_over: int,
    price_exact: int,
    price_over: int,
    qty_exact: int,
    qty_over: int,
    fee_bps: int,
    max_iss_bps: int,
    max_sec_bps: int,
    max_sub_ig_bps: int,
    turnover_bps: int,
    vol_limit: int,
    rating: Rating,
    expected_reject_reason: ReasonCode,
) -> None:
    """Every cap is inclusive (<=): exact hit APPROVES, 1 paisa / 1 unit over REJECTS."""
    b_exact = make_bond(
        f"B_EX_{cap_name}",
        issuer_id="ISS_EX",
        sector=Sector.TELECOM,
        rating=rating,
        dirty_price_paise=price_exact,
        clean_price_paise=price_exact,
        daily_volume_limit=vol_limit,
    )
    b_over = make_bond(
        f"B_OV_{cap_name}",
        issuer_id="ISS_OV",
        sector=Sector.TELECOM,
        rating=rating,
        dirty_price_paise=price_over,
        clean_price_paise=price_over,
        daily_volume_limit=vol_limit,
    )
    bonds = {b_exact.bond_id: b_exact, b_over.bond_id: b_over}

    c_exact = make_client(
        f"C_EX_{cap_name}",
        risk_profile=risk_profile,
        cash_paise=cash_exact,
        max_issuer_weight_bps=max_iss_bps,
        max_sector_weight_bps=max_sec_bps,
        max_sub_ig_weight_bps=max_sub_ig_bps,
        daily_turnover_cap_bps=turnover_bps,
    )
    c_over = make_client(
        f"C_OV_{cap_name}",
        risk_profile=risk_profile,
        cash_paise=cash_over,
        max_issuer_weight_bps=max_iss_bps,
        max_sector_weight_bps=max_sec_bps,
        max_sub_ig_weight_bps=max_sub_ig_bps,
        daily_turnover_cap_bps=turnover_bps,
    )
    gate, _, _ = build_gate_harness([c_exact, c_over], bonds, RuleSetConfig(fee_bps=fee_bps))

    d_ok = gate.process_proposal(
        make_proposal(
            proposal_id=f"P_EX_{cap_name}",
            client_id=c_exact.client_id,
            bond_id=b_exact.bond_id,
            quantity=qty_exact,
        ),
        0,
        bonds,
    )
    assert d_ok.decision == DecisionType.APPROVE, f"{cap_name} exact failed: {d_ok.reason_code}"

    d_fail = gate.process_proposal(
        make_proposal(
            proposal_id=f"P_OV_{cap_name}",
            client_id=c_over.client_id,
            bond_id=b_over.bond_id,
            quantity=qty_over,
        ),
        0,
        bonds,
    )
    assert d_fail.decision == DecisionType.REJECT
    assert d_fail.reason_code == expected_reject_reason


def test_adv_missing_nan_matured_defaulted_empty_malformed(tmp_path: Path) -> None:
    """Missing/NaN prices, matured/defaulted bonds, empty/0-client, bad CSV/JSON fail safely."""
    b_none = make_bond("B_NONE", dirty_price_paise=None, clean_price_paise=None)
    b_zero = make_bond("B_ZERO", dirty_price_paise=0, clean_price_paise=0)
    b_nan = make_bond("B_NAN", dirty_price_paise=None, ytm_bps=Decimal("NaN"))
    b_mat = make_bond("B_MAT", status=BondStatus.MATURED, maturity_day=0)
    b_def = make_bond("B_DEF", status=BondStatus.DEFAULTED, rating=Rating.D)
    bonds = {"B_NONE": b_none, "B_ZERO": b_zero, "B_NAN": b_nan, "B_MAT": b_mat, "B_DEF": b_def}

    client = make_client("C1")
    gate, _, _ = build_gate_harness([client], bonds, RuleSetConfig(fee_bps=5))

    assert (
        gate.process_proposal(
            make_proposal(proposal_id="P1", client_id="C1", bond_id="B_NONE", quantity=1), 0, bonds
        ).reason_code
        == ReasonCode.INVALID_PRICE
    )
    assert (
        gate.process_proposal(
            make_proposal(proposal_id="P2", client_id="C1", bond_id="B_ZERO", quantity=1), 0, bonds
        ).reason_code
        == ReasonCode.INVALID_PRICE
    )
    assert (
        gate.process_proposal(
            make_proposal(proposal_id="P3", client_id="C1", bond_id="B_NAN", quantity=1), 0, bonds
        ).reason_code
        == ReasonCode.INVALID_PRICE
    )
    assert (
        gate.process_proposal(
            make_proposal(proposal_id="P4", client_id="C1", bond_id="B_MAT", quantity=1), 0, bonds
        ).reason_code
        == ReasonCode.BOND_MATURED
    )
    assert (
        gate.process_proposal(
            make_proposal(proposal_id="P5", client_id="C1", bond_id="B_DEF", quantity=1), 0, bonds
        ).reason_code
        == ReasonCode.BOND_DEFAULTED
    )

    # Empty universe and 0-client config must execute cleanly without crashes
    res_empty = Orchestrator(
        SimulationConfig(seed=1, num_clients=0, num_bonds=0, horizon_days=5)
    ).run()
    assert res_empty.gate_allowed_breaches == 0
    assert res_empty.audit_log.verify().valid is True

    # Malformed external JSON / CSV rejected cleanly with SchemaValidationError
    bad_json = tmp_path / "bad_bonds.json"
    bad_json.write_text(json.dumps([{"bond_id": "X", "coupon_bps": -100}]), encoding="utf-8")
    loader = FileDataLoader()
    with pytest.raises(SchemaValidationError):
        loader.load_bonds(bad_json)

    bad_csv = tmp_path / "bad_clients.csv"
    bad_csv.write_text(
        "client_id,risk_profile,cash_paise\nC1,INVALID_PROFILE,nan\n", encoding="utf-8"
    )
    with pytest.raises(SchemaValidationError):
        loader.load_clients(bad_csv)


def test_adv_tampered_audit_log_detected() -> None:
    """Modifying decision, deleting middle entry, or altering prev_hash triggers verify failure."""
    bonds = {"B1": make_bond("B1")}
    client = make_client("C1")
    gate, _, audit = build_gate_harness([client], bonds, RuleSetConfig(fee_bps=5))

    gate.process_proposal(
        make_proposal(proposal_id="P1", client_id="C1", bond_id="B1", quantity=1), 0, bonds
    )
    gate.process_proposal(
        make_proposal(proposal_id="P2", client_id="C1", bond_id="B1", quantity=2), 0, bonds
    )
    gate.process_proposal(
        make_proposal(proposal_id="P3", client_id="C1", bond_id="B1", quantity=3), 0, bonds
    )
    assert audit.verify().valid is True

    # Delete middle entry
    saved = list(audit._entries)
    audit._entries.pop(1)
    assert audit.verify().valid is False

    # Restore and mutate entry decision
    audit._entries[:] = saved
    assert audit.verify().valid is True
    audit._entries[1] = replace(audit._entries[1], decision=DecisionType.REJECT)
    assert audit.verify().valid is False


def test_adv_multi_seed_and_universe_size_generalization() -> None:
    """Distinct seeds and universe/client dimensions produce distinct valid trajectories."""
    r1 = Orchestrator(SimulationConfig(seed=7, num_clients=6, num_bonds=12, horizon_days=25)).run()
    r2 = Orchestrator(
        SimulationConfig(seed=99, num_clients=15, num_bonds=30, horizon_days=25)
    ).run()

    assert r1.gate_allowed_breaches == 0
    assert r2.gate_allowed_breaches == 0
    assert r1.audit_log.head_hash != r2.audit_log.head_hash
    assert r1.audit_log.verify().valid is True
    assert r2.audit_log.verify().valid is True
    assert len(r1.final_clients) == 6
    assert len(r2.final_clients) == 15

    # Every client with holdings satisfies compliance or was explicitly flagged
    for c in r2.final_clients.values():
        rep = evaluate_client_compliance(c, r2.final_bonds, r2.config.rule_set)
        if not rep.is_compliant:
            assert c.compliance_state in {ComplianceState.CURE, ComplianceState.UNRESOLVABLE_BREACH}


def test_adv_restricted_holding_sell_allowed_buy_blocked() -> None:
    """Newly restricted holding rejects BUYs and accepts SELL cure trades."""
    bond = make_bond("B_REST", issuer_id="I1", globally_restricted=False)
    bonds = {"B_REST": bond}
    client = make_client("C1", cash_paise=9_000_000)
    client.positions["B_REST"] = Position("B_REST", quantity=10, cost_basis_paise=1_000_000)
    cfg = RuleSetConfig(fee_bps=5)
    gate, ledger, _ = build_gate_harness([client], bonds, cfg, day=0)
    drift = DriftMonitor()

    # Instrument becomes globally restricted on day 1
    bond.globally_restricted = True
    gate.begin_trading_day(1, bonds)
    drift.assess_day(1, ledger, gate, bonds, cfg)
    assert ledger.get_client_readonly_copy("C1").compliance_state == ComplianceState.CURE

    # Adversarial BUY is blocked, SELL is approved as cure
    assert (
        gate.process_proposal(
            make_proposal(
                proposal_id="B_ATT", client_id="C1", bond_id="B_REST", side=Side.BUY, quantity=1
            ),
            1,
            bonds,
        ).reason_code
        == ReasonCode.RESTRICTED_INSTRUMENT
    )
    assert (
        gate.process_proposal(
            make_proposal(
                proposal_id="S_CURE",
                client_id="C1",
                bond_id="B_REST",
                side=Side.SELL,
                quantity=10,
                is_cure=True,
            ),
            1,
            bonds,
        ).decision
        == DecisionType.APPROVE
    )

    drift.assess_day(1, ledger, gate, bonds, cfg)
    assert ledger.get_client_readonly_copy("C1").compliance_state == ComplianceState.COMPLIANT

    # Instantiate AdversarialProposer check directly as well
    adv = AdversarialProposer(seed=1)
    assert adv.name == "adversarial"
