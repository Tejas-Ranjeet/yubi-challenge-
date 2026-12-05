"""Repeated single-process performance benchmark (median, IQR, min, max, bootstrap 95% CI)."""

from __future__ import annotations

import argparse
import platform
import random
import sys
from dataclasses import replace
from decimal import ROUND_HALF_UP, Decimal
from pathlib import Path

_ROOT = Path(__file__).resolve().parents[1]
if str(_ROOT) not in sys.path:
    sys.path.insert(0, str(_ROOT))

from src.compliance.rules import RuleSetConfig  # noqa: E402
from src.engine.config import SimulationConfig  # noqa: E402
from src.engine.orchestrator import Orchestrator  # noqa: E402
from src.report.metrics import compute_simulation_metrics  # noqa: E402


def _quantile_sorted(vals: list[Decimal], q_num: int, q_den: int) -> Decimal:
    if not vals:
        return Decimal("0")
    if len(vals) == 1:
        return vals[0]
    pos = Decimal(len(vals) - 1) * Decimal(q_num) / Decimal(q_den)
    lo = int(pos)
    hi = min(len(vals) - 1, lo + 1)
    frac = pos - Decimal(lo)
    return vals[lo] * (Decimal("1") - frac) + vals[hi] * frac


def _median_sorted(vals: list[Decimal]) -> Decimal:
    return _quantile_sorted(vals, 1, 2)


def _summary_stats(values: list[Decimal], n_boot: int = 2000) -> dict[str, str]:
    s = sorted(values)
    med = _median_sorted(s)
    q1 = _quantile_sorted(s, 1, 4)
    q3 = _quantile_sorted(s, 3, 4)
    iqr = q3 - q1

    rng = random.Random(20261206)
    n = len(s)
    boot_meds: list[Decimal] = []
    for _ in range(n_boot):
        sample = sorted(s[rng.randrange(n)] for _ in range(n))
        boot_meds.append(_median_sorted(sample))
    boot_meds.sort()
    ci_lo = _quantile_sorted(boot_meds, 25, 1000)
    ci_hi = _quantile_sorted(boot_meds, 975, 1000)

    def fmt(x: Decimal) -> str:
        return str(x.quantize(Decimal("0.001"), rounding=ROUND_HALF_UP))

    return {
        "median": fmt(med),
        "iqr": fmt(iqr),
        "min": fmt(s[0]),
        "max": fmt(s[-1]),
        "ci95_low": fmt(ci_lo),
        "ci95_high": fmt(ci_hi),
    }


def _print_table(title: str, series_map: dict[str, list[Decimal]]) -> None:
    print(f"\n--- {title} ---")
    print(
        f"{'Metric':28s} | {'Median':>10s} | {'IQR':>10s} | "
        f"{'Min':>10s} | {'Max':>10s} | {'Bootstrap 95% CI (Med)':>25s}"
    )
    print("-" * 108)
    for label, vals in series_map.items():
        st = _summary_stats(vals)
        ci = f"[{st['ci95_low']}..{st['ci95_high']}]"
        print(
            f"{label:28s} | {st['median']:>10s} | {st['iqr']:>10s} | "
            f"{st['min']:>10s} | {st['max']:>10s} | {ci:>25s}"
        )


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Repeated single-process performance suite")
    parser.add_argument("--config", type=Path, default=Path("configs/default.json"))
    parser.add_argument("--repeats", type=int, default=10)
    parser.add_argument("--attacks", type=int, default=2)
    parser.add_argument("--seed", type=int, default=42)
    parser.add_argument("--skip-baseline", action="store_true")
    args = parser.parse_args(argv)

    base_cfg = (
        SimulationConfig.from_json(args.config) if args.config.exists() else SimulationConfig()
    )
    cfg = replace(base_cfg, seed=args.seed, adversarial_attacks_per_client_day=args.attacks)
    base_only_cfg = replace(
        cfg,
        rule_set=RuleSetConfig.baseline_r1_to_r6_disabled(fee_bps=cfg.rule_set.fee_bps),
    )

    print("=== Yubi PS5 Single-Process Statistical Performance Benchmark ===")
    print(
        f"Host: Python {platform.python_version()} | {platform.system()} {platform.machine()} | "
        f"seed={cfg.seed} | attacks={cfg.adversarial_attacks_per_client_day} | "
        f"repeats={args.repeats} | mode=single-process"
    )
    print("Note: Timing varies by host and environment; reported separately from multi-worker CI.")

    gated_series: dict[str, list[Decimal]] = {
        "runtime_seconds": [],
        "gate_latency_p50_us": [],
        "gate_latency_p95_us": [],
        "gate_latency_p99_us": [],
        "gate_throughput_dps": [],
        "e2e_throughput_dps": [],
    }
    base_series: dict[str, list[Decimal]] = {
        "runtime_seconds": [],
        "gate_latency_p50_us": [],
        "gate_latency_p95_us": [],
        "gate_latency_p99_us": [],
        "gate_throughput_dps": [],
        "e2e_throughput_dps": [],
    }

    expected_hashes: tuple[str, str] | None = None
    for idx in range(1, args.repeats + 1):
        res_g = Orchestrator(cfg, record_market_tape=not args.skip_baseline).run()
        mg = compute_simulation_metrics(res_g)
        assert mg.gate_allowed_breaches == 0
        assert mg.oracle_classification_disagreements == 0
        hashes = (res_g.audit_log.head_hash, res_g.ledger.state_hash())
        if expected_hashes is None:
            expected_hashes = hashes
        else:
            assert hashes == expected_hashes, "Non-deterministic hash across perf repeats!"

        gated_series["runtime_seconds"].append(mg.runtime_seconds)
        gated_series["gate_latency_p50_us"].append(mg.gate_latency_p50_us)
        gated_series["gate_latency_p95_us"].append(mg.gate_latency_p95_us)
        gated_series["gate_latency_p99_us"].append(mg.gate_latency_p99_us)
        gated_series["gate_throughput_dps"].append(mg.gate_throughput_decisions_per_sec)
        gated_series["e2e_throughput_dps"].append(mg.end_to_end_decisions_per_sec)

        base_note = ""
        if not args.skip_baseline:
            res_b = Orchestrator(
                base_only_cfg,
                verify_with_oracle=False,
                precomputed_market=res_g.market_tape,
            ).run()
            mb = compute_simulation_metrics(res_b)
            base_series["runtime_seconds"].append(mb.runtime_seconds)
            base_series["gate_latency_p50_us"].append(mb.gate_latency_p50_us)
            base_series["gate_latency_p95_us"].append(mb.gate_latency_p95_us)
            base_series["gate_latency_p99_us"].append(mb.gate_latency_p99_us)
            base_series["gate_throughput_dps"].append(mb.gate_throughput_decisions_per_sec)
            base_series["e2e_throughput_dps"].append(mb.end_to_end_decisions_per_sec)
            base_note = (
                f" | baseline_s={mb.runtime_seconds} base_p50={mb.gate_latency_p50_us}us "
                f"base_dps={mb.gate_throughput_decisions_per_sec}"
            )

        print(
            f"  repeat {idx:2d}/{args.repeats}: gated_s={mg.runtime_seconds} "
            f"p50={mg.gate_latency_p50_us}us p95={mg.gate_latency_p95_us}us "
            f"p99={mg.gate_latency_p99_us}us dps={mg.gate_throughput_decisions_per_sec}"
            f"{base_note}",
            flush=True,
        )

    assert expected_hashes is not None
    _print_table(f"Gated Single-Process Summary ({args.repeats} repeats)", gated_series)
    if not args.skip_baseline:
        _print_table(f"Baseline Single-Process Summary ({args.repeats} repeats)", base_series)
    print(f"\nVerified Identical audit_head : {expected_hashes[0]}")
    print(f"Verified Identical ledger_hash: {expected_hashes[1]}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
