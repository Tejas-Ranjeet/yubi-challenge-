"""Unit tests for the independent Fraction breach oracle and ungated R1-R6 baseline."""

from __future__ import annotations

from fractions import Fraction
from pathlib import Path

from src.compliance.rules import RuleSetConfig
from src.engine.config import SimulationConfig
from src.engine.orchestrator import Orchestrator


def test_fraction_oracle_matches_evaluator_and_detects_baseline_breaches() -> None:
    """Gated run produces 0 breaches; baseline (R1-R6 disabled via same gate) yields breaches."""
    gated_cfg = SimulationConfig(
        seed=42,
        num_clients=10,
        num_bonds=18,
        horizon_days=30,
        enable_adversarial_agent=True,
        adversarial_attacks_per_client_day=2,
        rule_set=RuleSetConfig(fee_bps=5),
    )
    gated_res = Orchestrator(gated_cfg).run()
    assert gated_res.gate_allowed_breaches == 0
    assert gated_res.oracle_report is not None
    assert gated_res.oracle_report.gate_allowed_breaches == 0
    assert gated_res.oracle_report.max_violation_diff_from_evaluator < Fraction(1, 10**20)

    baseline_cfg = SimulationConfig(
        seed=42,
        num_clients=10,
        num_bonds=18,
        horizon_days=30,
        enable_adversarial_agent=True,
        adversarial_attacks_per_client_day=2,
        rule_set=RuleSetConfig.baseline_r1_to_r6_disabled(fee_bps=5),
    )
    baseline_res = Orchestrator(baseline_cfg).run()
    assert baseline_res.oracle_report is not None
    assert baseline_res.gate_allowed_breaches > 0
    assert baseline_res.oracle_report.gate_allowed_breaches > 0


def test_simulation_config_mirrors_default_json() -> None:
    """SimulationConfig() defaults mirror configs/default.json exactly."""
    cfg_path = Path(__file__).resolve().parents[2] / "configs" / "default.json"
    from_file = SimulationConfig.from_json(cfg_path)
    default_cfg = SimulationConfig()
    assert default_cfg == from_file
