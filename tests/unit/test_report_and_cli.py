"""Unit tests for quantitative metrics, multi-seed benchmark, and CLI entrypoints."""

from __future__ import annotations

import json
from pathlib import Path

from src.engine.config import SimulationConfig
from src.engine.orchestrator import Orchestrator
from src.report.benchmark import run_benchmark_suite
from src.report.cli import main
from src.report.metrics import compute_simulation_metrics


def test_metrics_and_benchmark_suite_small() -> None:
    """Verify compute_simulation_metrics and run_benchmark_suite on small horizon."""
    cfg = SimulationConfig(seed=42, num_clients=4, num_bonds=8, horizon_days=15)
    res = Orchestrator(cfg).run()
    metrics = compute_simulation_metrics(res)

    assert metrics.gate_allowed_breaches == 0
    assert metrics.oracle_breaches == 0
    assert metrics.oracle_classification_disagreements == 0
    assert metrics.total_proposals == len(res.decisions)
    assert metrics.approved_proposals + metrics.rejected_proposals == metrics.total_proposals
    assert len(metrics.client_metrics) == 4
    assert metrics.gate_latency_p50_us >= 0
    assert metrics.gate_throughput_decisions_per_sec > 0

    bench = run_benchmark_suite(cfg, seeds=(42, 101), parallel=False)
    assert bench["seeds"] == [42, 101]


def test_cli_run_and_bench_entrypoints(tmp_path: Path, capsys: object) -> None:
    """Verify CLI run and bench subcommands execute cleanly on custom JSON config."""
    cfg_path = tmp_path / "mini.json"
    cfg_path.write_text(
        json.dumps(
            {
                "seed": 5,
                "num_clients": 3,
                "num_bonds": 6,
                "horizon_days": 10,
                "adversarial_attacks_per_client_day": 1,
                "proposer_soft_buffer_bps": 500,
                "shocks": [],
            }
        ),
        encoding="utf-8",
    )
    assert main(["run", "--config", str(cfg_path), "--attacks", "1"]) == 0
    assert main(["bench", "--config", str(cfg_path), "--attacks", "2"]) == 0
