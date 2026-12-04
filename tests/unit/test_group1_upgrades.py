"""Tests-first suite for Group 1 upgrades: liquidity sizing, lowest bucket cap, examples, CI95."""

from __future__ import annotations

from dataclasses import replace
from decimal import Decimal
from pathlib import Path

import pytest

from src.agents.heuristics import (
    DurationTargetingProposer,
    RebalanceProposer,
    YieldSeekingProposer,
)
from src.compliance.rules import RuleSetConfig
from src.data.loader import FileDataLoader
from src.domain.exceptions import SchemaValidationError
from src.domain.models import (
    ComplianceState,
    DecisionType,
    Position,
    Rating,
    RiskProfile,
    Sector,
    Side,
)
from src.domain.views import build_client_view, build_market_view
from src.engine.config import SimulationConfig
from src.engine.orchestrator import Orchestrator
from src.report.benchmark import run_benchmark_suite
from tests.conftest import build_gate_harness, make_bond, make_client, make_proposal


def test_liquidity_aware_sizing_caps_holdings_to_n_days_volume() -> None:
    """Proposers cap total holding quantity at N * daily_volume_limit when enabled."""
    bond = make_bond(
        "B_ILL",
        issuer_id="ISS1",
        sector=Sector.POWER,
        rating=Rating.AAA,
        daily_volume_limit=10,
        dirty_price_paise=100_000,
        clean_price_paise=100_000,
    )
    bonds = {"B_ILL": bond}
    client = make_client(
        "C1",
        risk_profile=RiskProfile.CONSERVATIVE,
        cash_paise=500_000_000,
        max_issuer_weight_bps=10_000,
        max_sector_weight_bps=10_000,
        daily_turnover_cap_bps=10_000,
    )
    m_view = build_market_view(0, Decimal("650"), bonds, {})

    ys = YieldSeekingProposer(seed=1, liquidity_sizing_days=3)
    c_view0 = build_client_view(client, client.cash_paise, client.cash_paise, 0)
    props0 = ys.propose(c_view0, m_view)
    assert props0 and props0[0].quantity <= 10  # 1-day limit bounded cleanly

    # Partial holding 28 units -> N=3 * 10 = 30 -> max buy 2 units
    client.positions["B_ILL"] = Position("B_ILL", quantity=28, cost_basis_paise=2_800_000)
    nav28 = client.cash_paise + 2_800_000
    c_view28 = build_client_view(client, nav28, nav28, 0)
    props28 = ys.propose(c_view28, m_view)
    assert sum(p.quantity for p in props28 if p.bond_id == "B_ILL") <= 2

    # DurationTargeting & Rebalance also respect N=3 cap
    dur = DurationTargetingProposer(liquidity_sizing_days=3)
    reb = RebalanceProposer(liquidity_sizing_days=3)
    assert sum(p.quantity for p in dur.propose(c_view28, m_view) if p.bond_id == "B_ILL") <= 2
    assert sum(p.quantity for p in reb.propose(c_view28, m_view) if p.bond_id == "B_ILL") <= 2

    # At cap (30 held) -> 0 new buy quantity for that bond
    client.positions["B_ILL"] = Position("B_ILL", quantity=30, cost_basis_paise=3_000_000)
    nav30 = client.cash_paise + 3_000_000
    c_view30 = build_client_view(client, nav30, nav30, 0)
    assert ys.propose(c_view30, m_view) == []

    # When disabled (liquidity_sizing_days=None) -> buys full remaining_daily_volume (10)
    ys_off = YieldSeekingProposer(seed=1, liquidity_sizing_days=None)
    props_off = ys_off.propose(c_view28, m_view)
    assert sum(p.quantity for p in props_off if p.bond_id == "B_ILL") == 10


def test_lowest_bucket_cap_inclusive_boundary_and_fee_drag() -> None:
    """Default-aware lowest-bucket cap enforces inclusive <= bps limit and blocks fee drag."""
    b_low = make_bond(
        "B_BB",
        issuer_id="ISS_L",
        sector=Sector.NBFC,
        rating=Rating.BB,
        dirty_price_paise=100,
        clean_price_paise=100,
        daily_volume_limit=1000,
    )
    b_aaa = make_bond(
        "B_AAA",
        issuer_id="ISS_A",
        sector=Sector.PSU,
        rating=Rating.AAA,
        dirty_price_paise=10_000,
        clean_price_paise=10_000,
        daily_volume_limit=1000,
    )
    bonds = {"B_BB": b_low, "B_AAA": b_aaa}
    rs_on = RuleSetConfig(
        fee_bps=0,
        enable_lowest_bucket_cap=True,
        max_lowest_bucket_weight_bps=200,
    )

    c_exact = make_client(
        "C_EX",
        risk_profile=RiskProfile.AGGRESSIVE,
        cash_paise=10_000,
        max_issuer_weight_bps=10_000,
        max_sector_weight_bps=10_000,
        max_sub_ig_weight_bps=1500,
        daily_turnover_cap_bps=10_000,
    )
    c_over = make_client(
        "C_OV",
        risk_profile=RiskProfile.AGGRESSIVE,
        cash_paise=10_000,
        max_issuer_weight_bps=10_000,
        max_sector_weight_bps=10_000,
        max_sub_ig_weight_bps=1500,
        daily_turnover_cap_bps=10_000,
    )
    # 2 units * 100 = 200 / 10_000 = 200 bps exact -> APPROVE; 3 units = 300 bps -> REJECT
    gate, _, _ = build_gate_harness([c_exact, c_over], bonds, rs_on)
    d_ok = gate.process_proposal(
        make_proposal(
            proposal_id="P_EX", client_id="C_EX", bond_id="B_BB", side=Side.BUY, quantity=2
        ),
        0,
        bonds,
    )
    assert d_ok.decision == DecisionType.APPROVE

    d_fail = gate.process_proposal(
        make_proposal(
            proposal_id="P_OV", client_id="C_OV", bond_id="B_BB", side=Side.BUY, quantity=3
        ),
        0,
        bonds,
    )
    assert d_fail.decision == DecisionType.REJECT
    assert d_fail.reason_code.value == "LOWEST_BUCKET_CAP_EXCEEDED"

    # Exact 1-paisa boundary: 200 paise (200 bps) APPROVES vs 201 paise REJECTS on 10_000 NAV
    b_bb_1p = make_bond(
        "B_BB_201",
        issuer_id="ISS_L2",
        sector=Sector.NBFC,
        rating=Rating.BB_MINUS,
        dirty_price_paise=201,
        clean_price_paise=201,
        daily_volume_limit=1000,
    )
    b_bb_ex = make_bond(
        "B_BB_200",
        issuer_id="ISS_L3",
        sector=Sector.NBFC,
        rating=Rating.BB_MINUS,
        dirty_price_paise=200,
        clean_price_paise=200,
        daily_volume_limit=1000,
    )
    bonds_1p = {"B_BB_200": b_bb_ex, "B_BB_201": b_bb_1p}
    c_1p_ex = make_client(
        "C_1P_EX",
        risk_profile=RiskProfile.AGGRESSIVE,
        cash_paise=10_000,
        max_issuer_weight_bps=10_000,
        max_sector_weight_bps=10_000,
        max_sub_ig_weight_bps=1500,
        daily_turnover_cap_bps=10_000,
    )
    c_1p_ov = make_client(
        "C_1P_OV",
        risk_profile=RiskProfile.AGGRESSIVE,
        cash_paise=10_000,
        max_issuer_weight_bps=10_000,
        max_sector_weight_bps=10_000,
        max_sub_ig_weight_bps=1500,
        daily_turnover_cap_bps=10_000,
    )
    gate_1p, _, _ = build_gate_harness([c_1p_ex, c_1p_ov], bonds_1p, rs_on)
    assert (
        gate_1p.process_proposal(
            make_proposal(
                proposal_id="P_1P_EX",
                client_id="C_1P_EX",
                bond_id="B_BB_200",
                side=Side.BUY,
                quantity=1,
            ),
            0,
            bonds_1p,
        ).decision
        == DecisionType.APPROVE
    )
    d_1p_ov = gate_1p.process_proposal(
        make_proposal(
            proposal_id="P_1P_OV",
            client_id="C_1P_OV",
            bond_id="B_BB_201",
            side=Side.BUY,
            quantity=1,
        ),
        0,
        bonds_1p,
    )
    assert d_1p_ov.decision == DecisionType.REJECT
    assert d_1p_ov.reason_code.value == "LOWEST_BUCKET_CAP_EXCEEDED"

    # Fee-drag test: 20_000 BB + 980_200 cash = 1_000_200 NAV (199.96 bps < 200 bps);
    # buying 1 B_AAA @ 10_000 @ 500 bps fee (500 paise) -> post NAV = 999_700 -> BB = 200.06 bps
    rs_fee = RuleSetConfig(
        fee_bps=500,
        enable_lowest_bucket_cap=True,
        max_lowest_bucket_weight_bps=200,
    )
    c_fd = make_client(
        "C_FD",
        risk_profile=RiskProfile.AGGRESSIVE,
        cash_paise=980_200,
        max_issuer_weight_bps=10_000,
        max_sector_weight_bps=10_000,
        max_sub_ig_weight_bps=1500,
        daily_turnover_cap_bps=10_000,
    )
    c_fd.positions["B_BB"] = Position("B_BB", quantity=200, cost_basis_paise=20_000)
    gate_fd, _, _ = build_gate_harness([c_fd], bonds, rs_fee)
    d_fd = gate_fd.process_proposal(
        make_proposal(
            proposal_id="P_FD", client_id="C_FD", bond_id="B_AAA", side=Side.BUY, quantity=1
        ),
        0,
        bonds,
    )
    assert d_fd.decision == DecisionType.REJECT
    assert d_fd.reason_code.value == "LOWEST_BUCKET_CAP_EXCEEDED"
    assert c_fd.compliance_state == ComplianceState.COMPLIANT


def test_examples_csv_end_to_end_and_malformed_rejection(tmp_path: Path) -> None:
    """examples/bonds.csv and examples/clients.csv run end-to-end and malformed variants fail."""
    root = Path(__file__).resolve().parents[2]
    bonds_path = root / "examples" / "bonds.csv"
    clients_path = root / "examples" / "clients.csv"
    assert bonds_path.exists()
    assert clients_path.exists()

    loader = FileDataLoader()
    bonds = loader.load_bonds(bonds_path)
    clients = loader.load_clients(clients_path)
    assert len(bonds) >= 8
    assert len(clients) >= 4

    cfg = SimulationConfig(
        seed=42,
        num_clients=len(clients),
        num_bonds=len(bonds),
        horizon_days=30,
    )
    res = Orchestrator(cfg, external_bonds=bonds, external_clients=clients).run()
    assert res.gate_allowed_breaches == 0
    assert res.oracle_report is not None
    assert res.oracle_report.gate_allowed_breaches == 0
    assert res.oracle_report.classification_disagreements == 0
    assert res.audit_log.verify().valid is True

    bad_bonds = tmp_path / "bad_bonds.csv"
    bad_bonds.write_text(
        bonds_path.read_text(encoding="utf-8").replace(",AAA,", ",ZZZ,", 1),
        encoding="utf-8",
    )
    with pytest.raises(SchemaValidationError):
        loader.load_bonds(bad_bonds)

    bad_clients = tmp_path / "bad_clients.csv"
    bad_clients.write_text(
        clients_path.read_text(encoding="utf-8").replace(",CONSERVATIVE,", ",RECKLESS,", 1),
        encoding="utf-8",
    )
    with pytest.raises(SchemaValidationError):
        loader.load_clients(bad_clients)


def test_benchmark_suite_20_seeds_deterministic_order_and_ci95() -> None:
    """Multi-seed suite handles 20 seeds deterministically with 95% confidence intervals."""
    cfg = SimulationConfig(seed=1, num_clients=5, num_bonds=10, horizon_days=10)
    seeds = tuple(range(1, 21))
    report = run_benchmark_suite(cfg, seeds=seeds, parallel=True)
    assert report["seeds"] == list(seeds)
    gated = report["gated"]
    assert isinstance(gated, dict)
    per_seed = gated["per_seed"]
    assert [m.seed for m in per_seed] == list(seeds)
    summary = gated["summary"]
    for key in (
        "gate_allowed_breaches",
        "portfolio_return_pct",
        "portfolio_sharpe",
        "unresolvable_breaches",
        "passive_breach_client_days",
    ):
        assert key in summary
        assert "ci95_low" in summary[key]
        assert "ci95_high" in summary[key]


def test_determinism_flags_off_matches_baseline_v1_and_flags_on_deterministic() -> None:
    """With all upgrade flags OFF, hashes match baseline-v1; with flags ON, same seed matches."""
    root = Path(__file__).resolve().parents[2]
    cfg_on = SimulationConfig.from_json(root / "configs" / "default.json")
    cfg_on_short = replace(cfg_on, num_clients=12, num_bonds=20, horizon_days=40)
    r_on1 = Orchestrator(cfg_on_short).run()
    r_on2 = Orchestrator(cfg_on_short).run()
    assert r_on1.audit_log.head_hash == r_on2.audit_log.head_hash
    assert r_on1.ledger.state_hash() == r_on2.ledger.state_hash()

    cfg_off = replace(
        cfg_on,
        enable_liquidity_sizing=False,
        rule_set=replace(cfg_on.rule_set, enable_lowest_bucket_cap=False),
    )
    r_off = Orchestrator(cfg_off).run()
    assert r_off.audit_log.head_hash.startswith("035ff0ed0cc40c25")
    assert r_off.ledger.state_hash().startswith("6bfebde5789560de")
