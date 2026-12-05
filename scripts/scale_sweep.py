"""Dynamic workload scaling sweep across 25/50/100/200 clients and scaled bonds."""

from __future__ import annotations

import itertools
import math
import platform
import sys
from dataclasses import replace
from pathlib import Path

_ROOT = Path(__file__).resolve().parents[1]
if str(_ROOT) not in sys.path:
    sys.path.insert(0, str(_ROOT))

from src.engine.config import SimulationConfig  # noqa: E402
from src.engine.orchestrator import Orchestrator  # noqa: E402
from src.report.metrics import compute_simulation_metrics  # noqa: E402


def main() -> int:
    base = SimulationConfig.from_json(Path("configs/default.json"))
    workloads: tuple[tuple[int, int], ...] = (
        (25, 25),
        (50, 50),
        (100, 100),
        (200, 200),
    )

    print("=== Yubi PS5 Dynamic Workload Scaling Sweep (504 trading days, seed=42, attacks=2) ===")
    print(f"Host: Python {platform.python_version()} | {platform.system()} {platform.machine()}")
    print(
        f"{'Workload':>12s} | {'Proposals':>10s} | {'Wall(s)':>9s} | "
        f"{'Gate p50(us)':>12s} | {'Gate dec/s':>11s} | {'Breaches':>8s} | {'Disagree':>8s}"
    )
    print("-" * 86)

    pts: list[tuple[int, float, int]] = []
    for num_clients, num_bonds in workloads:
        cfg = replace(base, num_clients=num_clients, num_bonds=num_bonds)
        res = Orchestrator(cfg).run()
        m = compute_simulation_metrics(res)
        assert m.gate_allowed_breaches == 0
        assert m.oracle_classification_disagreements == 0
        dt = float(m.runtime_seconds)
        pts.append((num_clients, dt, m.total_proposals))
        label = f"{num_clients}x{num_bonds}"
        p50_s = f"{m.gate_latency_p50_us!s}"
        dps_s = f"{m.gate_throughput_decisions_per_sec!s}"
        print(
            f"{label:>12s} | {m.total_proposals:>10d} | {dt:>9.3f} | "
            f"{p50_s:>12s} | {dps_s:>11s} | "
            f"{m.gate_allowed_breaches:>8d} | {m.oracle_classification_disagreements:>8d}",
            flush=True,
        )

    # Fit log-log slope alpha: T(C) = k * C^alpha across measured C in {25, 50, 100, 200}
    xs = [math.log(float(c)) for c, _, _ in pts]
    ys = [math.log(max(1e-6, dt)) for _, dt, _ in pts]
    mx = sum(xs) / len(xs)
    my = sum(ys) / len(ys)
    denom = sum((x - mx) ** 2 for x in xs)
    alpha = sum((x - mx) * (y - my) for x, y in zip(xs, ys, strict=True)) / denom
    log_k = my - alpha * mx
    k = math.exp(log_k)

    base_50_dt = next(dt for c, dt, _ in pts if c == 50)
    proj_500 = k * (500.0**alpha)
    print(f"\nMeasured power-law fit T(C) = {k:.4f} * C^{alpha:.3f} (clients=bonds=C, 504 days)")
    print(f"Observed 50x50 runtime: {base_50_dt:.3f}s")
    print(f"Empirical 10x client/bond projection (C=500) from fit: {proj_500:.1f}s")
    for (c1, t1, _), (c2, t2, _) in itertools.pairwise(pts):
        print(f"  Step {c1}->{c2} ({c2 / c1:.1f}x): runtime ratio = {t2 / t1:.2f}x")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
