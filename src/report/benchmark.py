"""Multi-seed benchmark runner and ungated baseline comparison."""

from __future__ import annotations

import os
import time
from collections.abc import Sequence
from concurrent.futures import ProcessPoolExecutor
from dataclasses import replace
from decimal import ROUND_HALF_UP, Decimal, localcontext

from src.compliance.rules import RuleSetConfig
from src.engine.config import SimulationConfig
from src.engine.orchestrator import Orchestrator
from src.report.metrics import SimulationMetrics, compute_simulation_metrics


def _run_single_config(cfg: SimulationConfig) -> SimulationMetrics:
    res = Orchestrator(cfg).run()
    return compute_simulation_metrics(res)


_T_CRIT_95: dict[int, Decimal] = {
    1: Decimal("12.706205"),
    2: Decimal("4.302653"),
    3: Decimal("3.182446"),
    4: Decimal("2.776445"),
    5: Decimal("2.570582"),
    6: Decimal("2.446912"),
    7: Decimal("2.364624"),
    8: Decimal("2.306004"),
    9: Decimal("2.262157"),
    10: Decimal("2.228139"),
    11: Decimal("2.200985"),
    12: Decimal("2.178813"),
    13: Decimal("2.160369"),
    14: Decimal("2.144787"),
    15: Decimal("2.131450"),
    16: Decimal("2.119905"),
    17: Decimal("2.109816"),
    18: Decimal("2.100922"),
    19: Decimal("2.093024"),
    20: Decimal("2.085963"),
    25: Decimal("2.059539"),
    30: Decimal("2.042272"),
}


def _t_crit_95(df: int) -> Decimal:
    if df <= 0:
        return Decimal("0")
    if df in _T_CRIT_95:
        return _T_CRIT_95[df]
    if df < 30:
        nearest = max(k for k in _T_CRIT_95 if k <= df)
        return _T_CRIT_95[nearest]
    return Decimal("1.959964")


def _mean_and_spread(values: Sequence[Decimal]) -> dict[str, str]:
    if not values:
        return {
            "mean": "0",
            "std": "0",
            "min": "0",
            "max": "0",
            "ci95_low": "0",
            "ci95_high": "0",
        }
    with localcontext() as ctx:
        ctx.prec = 28
        n = Decimal(len(values))
        mean_v = sum(values, Decimal("0")) / n
        if len(values) > 1:
            var_v = sum(((v - mean_v) ** 2 for v in values), Decimal("0")) / (n - Decimal("1"))
            std_v = var_v.sqrt()
            t_val = _t_crit_95(len(values) - 1)
            half_width = t_val * std_v / n.sqrt()
        else:
            std_v = Decimal("0")
            half_width = Decimal("0")
        ci_low = mean_v - half_width
        ci_high = mean_v + half_width
        return {
            "mean": str(mean_v.quantize(Decimal("0.0001"), rounding=ROUND_HALF_UP)),
            "std": str(std_v.quantize(Decimal("0.0001"), rounding=ROUND_HALF_UP)),
            "min": str(min(values)),
            "max": str(max(values)),
            "ci95_low": str(ci_low.quantize(Decimal("0.0001"), rounding=ROUND_HALF_UP)),
            "ci95_high": str(ci_high.quantize(Decimal("0.0001"), rounding=ROUND_HALF_UP)),
        }


def run_benchmark_suite(
    base_config: SimulationConfig,
    seeds: Sequence[int] = (42, 101, 202, 303, 404),
    parallel: bool = True,
) -> dict[str, object]:
    """Run gated multi-seed evaluation plus ungated baseline comparison."""
    t0 = time.perf_counter()
    gated_cfgs = [replace(base_config, seed=s) for s in seeds]
    baseline_cfgs = [
        replace(
            base_config,
            seed=s,
            rule_set=RuleSetConfig.baseline_r1_to_r6_disabled(fee_bps=base_config.rule_set.fee_bps),
        )
        for s in seeds
    ]

    all_cfgs = gated_cfgs + baseline_cfgs
    workers = 1
    if parallel and len(all_cfgs) > 1:
        workers = min(len(all_cfgs), os.cpu_count() or 1)
        with ProcessPoolExecutor(max_workers=workers) as pool:
            all_metrics = list(pool.map(_run_single_config, all_cfgs))
    else:
        all_metrics = [_run_single_config(cfg) for cfg in all_cfgs]

    n_seeds = len(seeds)
    gated_results = all_metrics[:n_seeds]
    baseline_results = all_metrics[n_seeds:]
    total_wall_sec = Decimal(str(time.perf_counter() - t0)).quantize(
        Decimal("0.001"), rounding=ROUND_HALF_UP
    )

    return {
        "seeds": list(seeds),
        "workers": workers,
        "total_wall_seconds": str(total_wall_sec),
        "gated": {
            "per_seed": gated_results,
            "summary": {
                "gate_allowed_breaches": _mean_and_spread(
                    [Decimal(m.gate_allowed_breaches) for m in gated_results]
                ),
                "oracle_disagreements": _mean_and_spread(
                    [Decimal(m.oracle_classification_disagreements) for m in gated_results]
                ),
                "passive_breach_episodes": _mean_and_spread(
                    [Decimal(m.passive_breaches) for m in gated_results]
                ),
                "passive_breach_client_days": _mean_and_spread(
                    [Decimal(m.passive_breach_client_days) for m in gated_results]
                ),
                "unresolvable_breaches": _mean_and_spread(
                    [Decimal(m.unresolvable_breaches) for m in gated_results]
                ),
                "mean_time_to_cure_days": _mean_and_spread(
                    [m.mean_time_to_cure_days for m in gated_results]
                ),
                "gate_latency_p50_us": _mean_and_spread(
                    [m.gate_latency_p50_us for m in gated_results]
                ),
                "gate_latency_p95_us": _mean_and_spread(
                    [m.gate_latency_p95_us for m in gated_results]
                ),
                "gate_latency_p99_us": _mean_and_spread(
                    [m.gate_latency_p99_us for m in gated_results]
                ),
                "gate_throughput_dps": _mean_and_spread(
                    [m.gate_throughput_decisions_per_sec for m in gated_results]
                ),
                "portfolio_return_pct": _mean_and_spread(
                    [m.portfolio_total_return_pct for m in gated_results]
                ),
                "portfolio_vol_pct": _mean_and_spread(
                    [m.portfolio_annualized_vol_pct for m in gated_results]
                ),
                "portfolio_sharpe": _mean_and_spread([m.portfolio_sharpe for m in gated_results]),
                "portfolio_max_drawdown_pct": _mean_and_spread(
                    [m.portfolio_max_drawdown_pct for m in gated_results]
                ),
                "mean_client_turnover_pct": _mean_and_spread(
                    [m.mean_client_turnover_pct for m in gated_results]
                ),
                "runtime_seconds": _mean_and_spread([m.runtime_seconds for m in gated_results]),
            },
        },
        "baseline": {
            "per_seed": baseline_results,
            "summary": {
                "gate_allowed_breaches": _mean_and_spread(
                    [Decimal(m.gate_allowed_breaches) for m in baseline_results]
                ),
                "portfolio_return_pct": _mean_and_spread(
                    [m.portfolio_total_return_pct for m in baseline_results]
                ),
                "portfolio_sharpe": _mean_and_spread(
                    [m.portfolio_sharpe for m in baseline_results]
                ),
                "portfolio_max_drawdown_pct": _mean_and_spread(
                    [m.portfolio_max_drawdown_pct for m in baseline_results]
                ),
                "mean_client_turnover_pct": _mean_and_spread(
                    [m.mean_client_turnover_pct for m in baseline_results]
                ),
            },
        },
    }
