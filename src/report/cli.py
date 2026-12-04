"""CLI entrypoint for `make run`, `make bench`, and `python -m src.report.cli`."""

from __future__ import annotations

import argparse
import platform
import sys
from dataclasses import replace
from pathlib import Path
from typing import cast

from src.engine.config import SimulationConfig
from src.engine.orchestrator import Orchestrator
from src.report.benchmark import run_benchmark_suite
from src.report.metrics import SimulationMetrics, compute_simulation_metrics


def _print_env_header(latency_env: str) -> None:
    print("=== Yubi Wealth Autonomous Portfolio Management System (PS5) ===")
    print(
        f"Environment: Python {platform.python_version()} | "
        f"{platform.system()} {platform.machine()} | RuleSet v1.0.0 | rf=0.0% | "
        f"LatencyEnv={latency_env}"
    )


def _print_single_run(label: str, m: SimulationMetrics) -> None:
    print(f"\n--- {label} (seed={m.seed}, runtime={m.runtime_seconds}s) ---")
    print(
        f"Proposals: total={m.total_proposals}, approved={m.approved_proposals}, "
        f"rejected={m.rejected_proposals}"
    )
    print(
        f"Compliance: gate_allowed_breaches={m.gate_allowed_breaches}, "
        f"oracle_breaches={m.oracle_breaches}, "
        f"oracle_disagreements={m.oracle_classification_disagreements}"
    )
    print(
        f"Drift & Cure: passive_episodes={m.passive_breaches}, "
        f"passive_client_days={m.passive_breach_client_days}, "
        f"unresolvable={m.unresolvable_breaches}, "
        f"cure_days(mean={m.mean_time_to_cure_days}, p50={m.p50_time_to_cure_days}, "
        f"max={m.max_time_to_cure_days})"
    )
    if m.passive_by_cause:
        print(f"Passive causes: {m.passive_by_cause}")
    if m.unresolvable_by_cause:
        print(f"Unresolvable causes: {m.unresolvable_by_cause}")
    if m.rejections_by_reason:
        print(f"Rejections by reason: {m.rejections_by_reason}")
    print(
        f"Gate Latency: p50={m.gate_latency_p50_us}us, p95={m.gate_latency_p95_us}us, "
        f"p99={m.gate_latency_p99_us}us | Gate-only={m.gate_throughput_decisions_per_sec} dec/s "
        f"| E2E={m.end_to_end_decisions_per_sec} dec/s"
    )
    print(
        f"Portfolio: return={m.portfolio_total_return_pct}%, "
        f"ann_vol={m.portfolio_annualized_vol_pct}%, sharpe={m.portfolio_sharpe}, "
        f"max_dd={m.portfolio_max_drawdown_pct}%, mean_turnover={m.mean_client_turnover_pct}%"
    )


def _run_cmd(config_path: Path, attacks_per_day: int) -> int:
    _print_env_header("single-process")
    base_cfg = (
        SimulationConfig.from_json(config_path) if config_path.exists() else SimulationConfig()
    )
    cfg = replace(base_cfg, adversarial_attacks_per_client_day=attacks_per_day)

    res_gated = Orchestrator(cfg).run()
    m_gated = compute_simulation_metrics(res_gated)
    _print_single_run("Gated Run (Full 2-Year, Bounded Adversarial Load, Single-Process)", m_gated)

    print(
        f"\nDeterminism: audit_verify={res_gated.audit_log.verify().valid}, "
        f"audit_head={res_gated.audit_log.head_hash[:16]}..., "
        f"ledger_hash={res_gated.ledger.state_hash()[:16]}..."
    )
    print(
        "Note: Baseline (R1-R6 disabled) & 5-seed parallel comparison "
        "run under 'make bench'."
    )
    print("\nSample Per-Client Summary (first 5 & last 2 of 50):")
    sample_clients = [*m_gated.client_metrics[:5], *m_gated.client_metrics[-2:]]
    for cm in sample_clients:
        print(
            f"  {cm.client_id} ({cm.risk_profile.value:12s}): "
            f"ret={cm.total_return_pct}%, vol={cm.annualized_vol_pct}%, "
            f"sharpe={cm.sharpe}, mdd={cm.max_drawdown_pct}%, turn={cm.turnover_pct}%"
        )
    return 0


def _bench_cmd(config_path: Path, attacks_per_day: int) -> int:
    base_cfg = (
        SimulationConfig.from_json(config_path) if config_path.exists() else SimulationConfig()
    )
    cfg = replace(base_cfg, adversarial_attacks_per_client_day=attacks_per_day)
    report = run_benchmark_suite(cfg, seeds=(42, 101, 202, 303, 404), parallel=True)
    workers = cast(int, report["workers"])
    _print_env_header(f"parallel ProcessPoolExecutor ({workers} workers)")

    print(
        f"\n=== Multi-Seed Benchmark (5 seeds, attacks/client/day={attacks_per_day}, "
        f"wall={report['total_wall_seconds']}s, rf=0.0%, workers={workers}) ==="
    )
    gated_section = cast(dict[str, object], report["gated"])
    base_section = cast(dict[str, object], report["baseline"])
    gated_summary = cast(dict[str, dict[str, str]], gated_section["summary"])
    base_summary = cast(dict[str, dict[str, str]], base_section["summary"])

    print("Gated 5-Seed Summary (mean +/- std [min..max]):")
    for k, stats in gated_summary.items():
        print(f"  {k:28s}: {stats['mean']} +/- {stats['std']} [{stats['min']} .. {stats['max']}]")
    print("\nBaseline (R1-R6 Disabled) 5-Seed Summary:")
    for k, stats in base_summary.items():
        print(f"  {k:28s}: {stats['mean']} +/- {stats['std']} [{stats['min']} .. {stats['max']}]")
    return 0


def main(argv: list[str] | None = None) -> int:
    """Parse CLI arguments, execute simulation/benchmarks, and print deterministic report."""
    parser = argparse.ArgumentParser(description="Yubi PS5 Portfolio Management CLI")
    sub = parser.add_subparsers(dest="command", required=False)

    p_run = sub.add_parser("run", help="Run single 50-client 2-year gated simulation")
    p_run.add_argument("--config", type=Path, default=Path("configs/default.json"))
    p_run.add_argument("--attacks", type=int, default=2)

    p_bench = sub.add_parser("bench", help="Run 5-seed full-load benchmark suite")
    p_bench.add_argument("--config", type=Path, default=Path("configs/default.json"))
    p_bench.add_argument("--attacks", type=int, default=7)

    args = parser.parse_args(argv)
    cmd = args.command or "run"
    if cmd == "bench":
        return _bench_cmd(args.config, args.attacks)
    cfg_path = getattr(args, "config", Path("configs/default.json"))
    attacks = getattr(args, "attacks", 2)
    return _run_cmd(cfg_path, attacks)


if __name__ == "__main__":
    sys.exit(main())
