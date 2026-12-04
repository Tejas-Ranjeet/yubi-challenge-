"""CLI entrypoint for `make run`, `make bench`, and `python -m src.report.cli`."""

from __future__ import annotations

import argparse
import platform
import sys
from dataclasses import replace
from pathlib import Path
from typing import cast

from src.compliance.rules import RuleSetConfig
from src.engine.config import SimulationConfig
from src.engine.orchestrator import Orchestrator
from src.report.benchmark import run_benchmark_suite
from src.report.diagnostics import (
    explain_proposal,
    export_audit_bundle,
    verify_audit_bundle,
)
from src.report.html_report import write_offline_html_report
from src.report.metrics import SimulationMetrics, compute_simulation_metrics
from src.report.stress import format_stress_table, run_stress_suite

_DEFAULT_AUDIT_OUT = Path("reports/last_run_audit.json")
_DEFAULT_HTML_OUT = Path("reports/report.html")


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


def _apply_cli_overrides(cfg: SimulationConfig, args: argparse.Namespace) -> SimulationConfig:
    seed = getattr(args, "seed", None)
    num_clients = getattr(args, "num_clients", None)
    num_bonds = getattr(args, "num_bonds", None)
    horizon_days = getattr(args, "horizon_days", None)
    max_issuer_bps = getattr(args, "max_issuer_bps", None)
    max_sector_bps = getattr(args, "max_sector_bps", None)
    soft_buffer_bps = getattr(args, "soft_buffer_bps", None)
    attacks = getattr(args, "attacks", None)
    liquidity_days = getattr(args, "liquidity_days", None)
    disable_upgrades = bool(getattr(args, "disable_upgrades", False))

    rs = cfg.rule_set
    if disable_upgrades:
        rs = replace(rs, enable_lowest_bucket_cap=False)

    enable_liq = cfg.enable_liquidity_sizing
    liq_days = cfg.liquidity_sizing_days
    if disable_upgrades:
        enable_liq = False
    elif liquidity_days is not None:
        if liquidity_days <= 0:
            enable_liq = False
        else:
            enable_liq = True
            liq_days = liquidity_days

    return replace(
        cfg,
        seed=seed if seed is not None else cfg.seed,
        num_clients=num_clients if num_clients is not None else cfg.num_clients,
        num_bonds=num_bonds if num_bonds is not None else cfg.num_bonds,
        horizon_days=horizon_days if horizon_days is not None else cfg.horizon_days,
        override_max_issuer_bps=(
            max_issuer_bps if max_issuer_bps is not None else cfg.override_max_issuer_bps
        ),
        override_max_sector_bps=(
            max_sector_bps if max_sector_bps is not None else cfg.override_max_sector_bps
        ),
        proposer_soft_buffer_bps=(
            soft_buffer_bps if soft_buffer_bps is not None else cfg.proposer_soft_buffer_bps
        ),
        adversarial_attacks_per_client_day=(
            attacks if attacks is not None else cfg.adversarial_attacks_per_client_day
        ),
        enable_liquidity_sizing=enable_liq,
        liquidity_sizing_days=liq_days,
        rule_set=rs,
    )


def _run_cmd(args: argparse.Namespace) -> int:
    _print_env_header("single-process")
    config_path: Path = getattr(args, "config", Path("configs/default.json"))
    base_cfg = (
        SimulationConfig.from_json(config_path) if config_path.exists() else SimulationConfig()
    )
    cfg = _apply_cli_overrides(base_cfg, args)

    res_gated = Orchestrator(cfg, record_market_tape=True).run()
    m_gated = compute_simulation_metrics(res_gated)
    _print_single_run("Gated Run (Full Horizon, Single-Process)", m_gated)

    base_only_cfg = replace(
        cfg,
        rule_set=RuleSetConfig.baseline_r1_to_r6_disabled(fee_bps=cfg.rule_set.fee_bps),
    )
    res_base = Orchestrator(
        base_only_cfg,
        verify_with_oracle=False,
        precomputed_market=res_gated.market_tape,
    ).run()
    m_base = compute_simulation_metrics(res_base)

    audit_out: Path = getattr(args, "audit_out", _DEFAULT_AUDIT_OUT)
    html_out: Path = getattr(args, "html_out", _DEFAULT_HTML_OUT)
    export_audit_bundle(res_gated, audit_out)
    write_offline_html_report(html_out, res_gated, m_gated, base_m=m_base, base_res=res_base)

    print("\nSample Per-Client Summary (first 5 & last 2):")
    sample_clients = [*m_gated.client_metrics[:5], *m_gated.client_metrics[-2:]]
    for cm in sample_clients:
        print(
            f"  {cm.client_id} ({cm.risk_profile.value:12s}): "
            f"ret={cm.total_return_pct}%, vol={cm.annualized_vol_pct}%, "
            f"sharpe={cm.sharpe}, mdd={cm.max_drawdown_pct}%, turn={cm.turnover_pct}%"
        )

    audit_ok = res_gated.audit_log.verify().valid
    print("\n==================== FINAL DEMO SUMMARY ====================")
    print(
        f"  Gate-Allowed Breaches: {m_gated.gate_allowed_breaches} "
        f"(Baseline Breaches: {m_base.gate_allowed_breaches})"
    )
    print(f"  Oracle Disagreements : {m_gated.oracle_classification_disagreements}")
    print(f"  Audit Verification   : {'PASS' if audit_ok else 'FAIL'} (SHA-256 chain valid)")
    print(f"  Audit Head Hash      : {res_gated.audit_log.head_hash}")
    print(f"  Ledger State Hash    : {res_gated.ledger.state_hash()}")
    print(
        f"  Single-Process Time  : {m_gated.runtime_seconds}s "
        f"(baseline={m_base.runtime_seconds}s)"
    )
    print(f"  HTML Report          : {html_out}")
    print(f"  Audit Bundle         : {audit_out}")
    print("============================================================")
    return 0 if audit_ok and m_gated.gate_allowed_breaches == 0 else 1


DEFAULT_BENCH_SEEDS: tuple[int, ...] = (
    42,
    101,
    202,
    303,
    404,
    505,
    606,
    707,
    808,
    909,
    1010,
    1111,
    1212,
    1313,
    1414,
    1515,
    1616,
    1717,
    1818,
    1919,
)


def _bench_cmd(config_path: Path, attacks_per_day: int) -> int:
    base_cfg = (
        SimulationConfig.from_json(config_path) if config_path.exists() else SimulationConfig()
    )
    cfg = replace(base_cfg, adversarial_attacks_per_client_day=attacks_per_day)
    seeds = DEFAULT_BENCH_SEEDS
    report = run_benchmark_suite(cfg, seeds=seeds, parallel=True)
    workers = cast(int, report["workers"])
    _print_env_header(f"parallel ProcessPoolExecutor ({workers} workers)")

    print(
        f"\n=== Multi-Seed Benchmark ({len(seeds)} seeds, attacks/client/day={attacks_per_day}, "
        f"wall={report['total_wall_seconds']}s, rf=0.0%, workers={workers}) ==="
    )
    gated_section = cast(dict[str, object], report["gated"])
    base_section = cast(dict[str, object], report["baseline"])
    gated_summary = cast(dict[str, dict[str, str]], gated_section["summary"])
    base_summary = cast(dict[str, dict[str, str]], base_section["summary"])

    print(f"Gated {len(seeds)}-Seed Summary (mean +/- std | 95% CI [low..high] | [min..max]):")
    for k, stats in gated_summary.items():
        print(
            f"  {k:28s}: {stats['mean']} +/- {stats['std']} "
            f"| CI95=[{stats['ci95_low']}..{stats['ci95_high']}] "
            f"| [{stats['min']}..{stats['max']}]"
        )
    print(f"\nBaseline (R1-R6 Disabled) {len(seeds)}-Seed Summary:")
    for k, stats in base_summary.items():
        print(
            f"  {k:28s}: {stats['mean']} +/- {stats['std']} "
            f"| CI95=[{stats['ci95_low']}..{stats['ci95_high']}] "
            f"| [{stats['min']}..{stats['max']}]"
        )
    return 0


def _stress_cmd(args: argparse.Namespace) -> int:
    config_path: Path = getattr(args, "config", Path("configs/default.json"))
    base_cfg = (
        SimulationConfig.from_json(config_path) if config_path.exists() else SimulationConfig()
    )
    cfg = _apply_cli_overrides(base_cfg, args)
    results = run_stress_suite(cfg, parallel=True)
    _print_env_header("parallel stress suite (4 scenarios)")
    print(f"\n=== Named Stress Scenarios (seed={cfg.seed}, horizon={cfg.horizon_days}d) ===")
    print(format_stress_table(results))
    any_breach = any(
        r.gate_allowed_breaches != 0 or r.oracle_disagreements != 0 for r in results
    )
    return 1 if any_breach else 0


def _add_simulation_override_args(p: argparse.ArgumentParser) -> None:
    p.add_argument("--config", type=Path, default=Path("configs/default.json"))
    p.add_argument("--seed", type=int, default=None)
    p.add_argument("--num-clients", type=int, default=None)
    p.add_argument("--num-bonds", type=int, default=None)
    p.add_argument("--horizon-days", type=int, default=None)
    p.add_argument("--max-issuer-bps", type=int, default=None)
    p.add_argument("--max-sector-bps", type=int, default=None)
    p.add_argument("--soft-buffer-bps", type=int, default=None)
    p.add_argument("--attacks", type=int, default=2)
    p.add_argument("--liquidity-days", type=int, default=None)
    p.add_argument("--disable-upgrades", action="store_true")


def main(argv: list[str] | None = None) -> int:
    """Parse CLI arguments, execute simulation/benchmarks, and print deterministic report."""
    parser = argparse.ArgumentParser(description="Yubi PS5 Portfolio Management CLI")
    sub = parser.add_subparsers(dest="command", required=False)

    p_run = sub.add_parser("run", help="Run single 50-client 2-year gated simulation")
    _add_simulation_override_args(p_run)
    p_run.add_argument("--audit-out", type=Path, default=_DEFAULT_AUDIT_OUT)
    p_run.add_argument("--html-out", type=Path, default=_DEFAULT_HTML_OUT)

    p_bench = sub.add_parser("bench", help="Run 20-seed parallel benchmark suite")
    p_bench.add_argument("--config", type=Path, default=Path("configs/default.json"))
    p_bench.add_argument("--attacks", type=int, default=2)

    p_stress = sub.add_parser("stress", help="Run named market stress scenarios")
    _add_simulation_override_args(p_stress)

    p_verify = sub.add_parser("verify-audit", help="Verify audit hash chain and ledger replay")
    p_verify.add_argument("--audit-file", type=Path, default=_DEFAULT_AUDIT_OUT)

    p_explain = sub.add_parser("explain", help="Explain rule chain for a proposal_id")
    p_explain.add_argument("proposal_id", type=str)
    p_explain.add_argument("--audit-file", type=Path, default=_DEFAULT_AUDIT_OUT)

    args = parser.parse_args(argv)
    cmd = args.command or "run"
    if cmd == "bench":
        return _bench_cmd(args.config, args.attacks)
    if cmd == "stress":
        return _stress_cmd(args)
    if cmd == "verify-audit":
        ok, msg = verify_audit_bundle(args.audit_file)
        print(msg)
        return 0 if ok else 1
    if cmd == "explain":
        ok, msg = explain_proposal(args.audit_file, args.proposal_id)
        print(msg)
        return 0 if ok else 1
    return _run_cmd(args)


if __name__ == "__main__":
    sys.exit(main())
