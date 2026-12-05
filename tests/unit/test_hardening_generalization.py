"""Hardening tests: unseen generalization, CLI Hypothesis, and ComplianceGate cache."""

from __future__ import annotations

from dataclasses import replace
from decimal import Decimal
from pathlib import Path

import pytest
from hypothesis import given, settings
from hypothesis import strategies as st

from src.compliance.gate import ComplianceGate
from src.compliance.rules import RuleSetConfig
from src.domain.models import Position, Rating, Sector
from src.engine.config import SimulationConfig
from src.engine.orchestrator import Orchestrator
from src.ledger.audit import AuditLog
from src.ledger.ledger import Ledger
from src.market.simulator import CorporateActionEvent, MarketSimulator
from src.report.cli import main
from src.report.diagnostics import export_audit_bundle, verify_audit_bundle
from tests.conftest import make_bond, make_client, make_proposal


def _assert_run_generalizes(res: object, tmp_path: Path, tag: str) -> None:
    from src.engine.orchestrator import SimulationResult

    assert isinstance(res, SimulationResult)
    assert res.gate_allowed_breaches == 0
    assert res.oracle_report is not None
    assert res.oracle_report.gate_allowed_breaches == 0
    assert res.oracle_report.classification_disagreements == 0
    for cid in res.ledger.client_ids():
        assert res.ledger.reconcile_client(cid, res.final_bonds)
    bundle = tmp_path / f"{tag}_audit.json"
    export_audit_bundle(res, bundle)
    ok, msg = verify_audit_bundle(bundle)
    assert ok, msg


@pytest.mark.parametrize("seed", [7777, 12345, 99991])
def test_generalization_unseen_seeds(seed: int, tmp_path: Path) -> None:
    """Unseen seeds hold 0 gate breaches, 0 oracle disagreements, I12, and audit replay."""
    cfg = SimulationConfig(seed=seed, num_clients=12, num_bonds=20, horizon_days=45)
    res = Orchestrator(cfg).run()
    _assert_run_generalizes(res, tmp_path, f"seed_{seed}")


@pytest.mark.parametrize(
    ("num_clients", "num_bonds", "horizon_days"),
    [
        (1, 1, 504),
        (10, 20, 120),
        (200, 100, 30),
    ],
)
def test_generalization_universe_sizes(
    num_clients: int,
    num_bonds: int,
    horizon_days: int,
    tmp_path: Path,
) -> None:
    """Extreme/scaled universes (1x1, 10x20, 200x100) hold zero-breach and replay invariants."""
    cfg = SimulationConfig(
        seed=7777,
        num_clients=num_clients,
        num_bonds=num_bonds,
        horizon_days=horizon_days,
    )
    res = Orchestrator(cfg).run()
    _assert_run_generalizes(res, tmp_path, f"sz_{num_clients}x{num_bonds}")


@given(
    max_issuer_bps=st.integers(min_value=100, max_value=10_000),
    max_sector_bps=st.integers(min_value=200, max_value=10_000),
    soft_buffer_bps=st.integers(min_value=0, max_value=9_000),
    liquidity_days=st.integers(min_value=0, max_value=10),
)
@settings(derandomize=True, max_examples=8, deadline=None)
def test_cli_config_override_hypothesis_zero_breaches(
    tmp_path_factory: pytest.TempPathFactory,
    max_issuer_bps: int,
    max_sector_bps: int,
    soft_buffer_bps: int,
    liquidity_days: int,
) -> None:
    """Random CLI cap/buffer/sizing overrides never produce a gate-allowed breach."""
    work = tmp_path_factory.mktemp("cli_hyp")
    audit_path = work / "audit.json"
    html_path = work / "report.html"
    rc = main(
        [
            "run",
            "--seed",
            "7777",
            "--num-clients",
            "5",
            "--num-bonds",
            "10",
            "--horizon-days",
            "15",
            "--max-issuer-bps",
            str(max_issuer_bps),
            "--max-sector-bps",
            str(max_sector_bps),
            "--soft-buffer-bps",
            str(soft_buffer_bps),
            "--liquidity-days",
            str(liquidity_days),
            "--audit-out",
            str(audit_path),
            "--html-out",
            str(html_path),
        ]
    )
    assert rc == 0
    ok, msg = verify_audit_bundle(audit_path)
    assert ok, msg


def test_cache_pre_report_parity_multi_day() -> None:
    """cache_pre_report=True and False yield byte-identical audit and ledger hashes."""
    cfg = SimulationConfig(seed=42, num_clients=10, num_bonds=20, horizon_days=25)
    from src.agents.adversarial import AdversarialProposer
    from src.agents.heuristics import YieldSeekingProposer
    from src.domain.views import build_market_view
    from src.engine.config import generate_clients
    from src.ledger.ledger import clone_client_account

    def run_direct(use_cache: bool) -> tuple[str, str]:
        mkt = MarketSimulator(seed=cfg.seed, num_bonds=cfg.num_bonds, horizon_days=cfg.horizon_days)
        clients = generate_clients(cfg.seed, cfg.num_clients, sorted(mkt.bonds))
        audit = AuditLog()
        cloned = [clone_client_account(c) for c in clients]
        ledger, tok = Ledger.create_with_gate_token(cloned, audit)
        gate = ComplianceGate(ledger, tok, cfg.rule_set, cache_pre_report=use_cache)
        ys = YieldSeekingProposer(seed=cfg.seed, rule_set=cfg.rule_set, liquidity_sizing_days=3)
        adv = AdversarialProposer(seed=cfg.seed, max_attacks_per_call=2, rule_set=cfg.rule_set)
        for day in range(cfg.horizon_days):
            step_res = mkt.step_day(day)
            gate.begin_trading_day(day, mkt.bonds)
            for ev in step_res.corporate_actions:
                gate.apply_corporate_action(ev, mkt.bonds)
            m_view = build_market_view(day, step_res.base_rate_bps, mkt.bonds, {})
            for cid in ledger.client_ids():
                for prop_agent in (ys, adv):
                    c_view = gate.get_client_view(cid, mkt.bonds)
                    for p in prop_agent.propose(c_view, m_view):
                        gate.process_proposal(p, day, mkt.bonds)
        return audit.head_hash, ledger.state_hash()

    assert run_direct(True) == run_direct(False)


def test_cache_pre_report_invalidated_on_corporate_action_and_day_roll() -> None:
    """Corporate action and begin_trading_day MUST clear cached ViolationReport."""
    # Part 1: Corporate action coupon payment cures a breach (pre_v > 0 -> pre_v == 0)
    b_iss = make_bond(
        "B_ISS",
        issuer_id="ISS_1",
        sector=Sector.PSU,
        rating=Rating.AAA,
        dirty_price_paise=100,
        clean_price_paise=100,
        daily_volume_limit=10_000,
    )
    b_src = make_bond(
        "B_SRC",
        issuer_id="ISS_2",
        sector=Sector.BANKING,
        rating=Rating.AAA,
        dirty_price_paise=100,
        clean_price_paise=100,
        daily_volume_limit=10_000,
    )
    b_safe = make_bond(
        "B_SAFE",
        issuer_id="ISS_3",
        sector=Sector.TELECOM,
        rating=Rating.AAA,
        dirty_price_paise=100,
        clean_price_paise=100,
        daily_volume_limit=10_000,
    )
    bonds = {"B_ISS": b_iss, "B_SRC": b_src, "B_SAFE": b_safe}
    c1 = make_client(
        "C1",
        cash_paise=4100,
        max_issuer_weight_bps=3000,
        max_sector_weight_bps=10_000,
        daily_turnover_cap_bps=10_000,
    )
    c1.positions["B_ISS"] = Position("B_ISS", quantity=31, cost_basis_paise=3100)
    c1.positions["B_SRC"] = Position("B_SRC", quantity=28, cost_basis_paise=2800)
    audit = AuditLog()
    ledger, tok = Ledger.create_with_gate_token([c1], audit)
    gate = ComplianceGate(ledger, tok, RuleSetConfig(fee_bps=0), cache_pre_report=True)
    gate.begin_trading_day(0, bonds)

    # Warm cache while in breach (ISS_1 = 31% > 30%, ISS_2 = 28% <= 30%)
    warm = gate.process_proposal(
        make_proposal(proposal_id="P_WARM", client_id="C1", bond_id="B_SAFE", quantity=0),
        0,
        bonds,
    )
    assert warm.violation_before == Decimal("0.01")

    # Corporate action coupon adds 28 * 40 = 1_120 cash -> NAV=11_120, ISS_1=27.88% <= 30%
    gate.apply_corporate_action(
        CorporateActionEvent(
            day=0,
            bond_id="B_SRC",
            event_kind="COUPON_PAID",
            cash_per_unit_paise=40,
        ),
        bonds,
    )
    post_ca = gate.process_proposal(
        make_proposal(proposal_id="P_CA", client_id="C1", bond_id="B_SAFE", quantity=1),
        0,
        bonds,
    )
    assert post_ca.violation_before == Decimal("0")
    assert post_ca.decision.value == "APPROVE"

    # Part 2: Day roll repricing pushes compliant holding into breach (pre_v == 0 -> pre_v > 0)
    b_iss_d0 = replace(b_iss, dirty_price_paise=100, clean_price_paise=100)
    b_src1_d0 = make_bond(
        "B_SRC1",
        issuer_id="ISS_2",
        sector=Sector.BANKING,
        rating=Rating.AAA,
        dirty_price_paise=100,
        clean_price_paise=100,
        daily_volume_limit=10_000,
    )
    b_src2_d0 = make_bond(
        "B_SRC2",
        issuer_id="ISS_4",
        sector=Sector.POWER,
        rating=Rating.AAA,
        dirty_price_paise=100,
        clean_price_paise=100,
        daily_volume_limit=10_000,
    )
    b_safe_d0 = replace(b_safe, dirty_price_paise=100, clean_price_paise=100)
    bonds_d0 = {
        "B_ISS": b_iss_d0,
        "B_SRC1": b_src1_d0,
        "B_SRC2": b_src2_d0,
        "B_SAFE": b_safe_d0,
    }

    c2 = make_client(
        "C2",
        cash_paise=2000,
        max_issuer_weight_bps=3000,
        max_sector_weight_bps=10_000,
        daily_turnover_cap_bps=10_000,
    )
    c2.positions["B_ISS"] = Position("B_ISS", quantity=28, cost_basis_paise=2800)
    c2.positions["B_SRC1"] = Position("B_SRC1", quantity=26, cost_basis_paise=2600)
    c2.positions["B_SRC2"] = Position("B_SRC2", quantity=26, cost_basis_paise=2600)
    audit2 = AuditLog()
    ledger2, tok2 = Ledger.create_with_gate_token([c2], audit2)
    gate2 = ComplianceGate(ledger2, tok2, RuleSetConfig(fee_bps=0), cache_pre_report=True)
    gate2.begin_trading_day(0, bonds_d0)

    # Warm day-0 cache while compliant (ISS_1=28%, ISS_2=26%, ISS_4=26%, cash=20%)
    d0 = gate2.process_proposal(
        make_proposal(proposal_id="P_D0", client_id="C2", bond_id="B_SAFE", quantity=0),
        0,
        bonds_d0,
    )
    assert d0.violation_before == Decimal("0")

    # Day 1: B_SRC1 & B_SRC2 drop 50% -> NAV=7_400 -> ISS_1=2800/7400=37.84% > 30% (breach!)
    bonds_d1 = {
        "B_ISS": b_iss_d0,
        "B_SRC1": replace(b_src1_d0, dirty_price_paise=50, clean_price_paise=50),
        "B_SRC2": replace(b_src2_d0, dirty_price_paise=50, clean_price_paise=50),
        "B_SAFE": b_safe_d0,
    }
    gate2.begin_trading_day(1, bonds_d1)
    d1 = gate2.process_proposal(
        make_proposal(proposal_id="P_D1", client_id="C2", bond_id="B_ISS", quantity=1),
        1,
        bonds_d1,
    )
    assert d1.violation_before > Decimal("0")
    assert d1.decision.value == "REJECT"
    assert d1.reason_code.value == "MAX_ISSUER_WEIGHT_EXCEEDED"
