"""Named market stress scenario suite and tabular reporting."""

from __future__ import annotations

import os
from collections.abc import Sequence
from concurrent.futures import ProcessPoolExecutor
from dataclasses import dataclass, replace

from src.domain.models import MarketShock, Sector, ShockType
from src.engine.config import SimulationConfig
from src.engine.orchestrator import Orchestrator
from src.report.metrics import compute_simulation_metrics


@dataclass(frozen=True)
class StressScenarioResult:
    """Measured compliance and cure telemetry for one named market stress scenario."""

    name: str
    description: str
    passive_episodes: int
    eod_client_days: int
    cures_completed: int
    unresolvable_breaches: int
    unresolvable_causes: dict[str, int]
    gate_allowed_breaches: int
    oracle_disagreements: int
    runtime_seconds: str


STRESS_SCENARIOS: tuple[tuple[str, str, tuple[MarketShock, ...]], ...] = (
    (
        "rate_plus_300bps",
        "Instant +300 bps Vasicek rate spike at day 60",
        (
            MarketShock(
                day=60,
                shock_type=ShockType.RATE_SPIKE,
                rate_delta_bps=300,
                duration_days=1,
            ),
        ),
    ),
    (
        "sector_default_cluster",
        "NBFC (-6 notches) + POWER (-5 notches) severe credit shock cluster",
        (
            MarketShock(
                day=60,
                shock_type=ShockType.SECTOR_CREDIT_EVENT,
                sector=Sector.NBFC,
                downgrade_notches=6,
                duration_days=10,
            ),
            MarketShock(
                day=65,
                shock_type=ShockType.SECTOR_CREDIT_EVENT,
                sector=Sector.POWER,
                downgrade_notches=5,
                duration_days=10,
            ),
        ),
    ),
    (
        "multi_bond_liquidity_freeze",
        "Zero-liquidity freeze across POWER, NBFC, and INFRA (10 days)",
        (
            MarketShock(
                day=90,
                shock_type=ShockType.LIQUIDITY_FREEZE,
                sector=Sector.POWER,
                liquidity_multiplier_bps=0,
                duration_days=10,
            ),
            MarketShock(
                day=90,
                shock_type=ShockType.LIQUIDITY_FREEZE,
                sector=Sector.NBFC,
                liquidity_multiplier_bps=0,
                duration_days=10,
            ),
            MarketShock(
                day=90,
                shock_type=ShockType.LIQUIDITY_FREEZE,
                sector=Sector.INFRA,
                liquidity_multiplier_bps=0,
                duration_days=10,
            ),
        ),
    ),
    (
        "downgrade_wave",
        "Staggered -2 notch downgrades across 5 corporate sectors",
        (
            MarketShock(
                day=50,
                shock_type=ShockType.SECTOR_CREDIT_EVENT,
                sector=Sector.BANKING,
                downgrade_notches=2,
                duration_days=5,
            ),
            MarketShock(
                day=90,
                shock_type=ShockType.SECTOR_CREDIT_EVENT,
                sector=Sector.NBFC,
                downgrade_notches=2,
                duration_days=5,
            ),
            MarketShock(
                day=130,
                shock_type=ShockType.SECTOR_CREDIT_EVENT,
                sector=Sector.POWER,
                downgrade_notches=2,
                duration_days=5,
            ),
            MarketShock(
                day=170,
                shock_type=ShockType.SECTOR_CREDIT_EVENT,
                sector=Sector.INFRA,
                downgrade_notches=2,
                duration_days=5,
            ),
            MarketShock(
                day=210,
                shock_type=ShockType.SECTOR_CREDIT_EVENT,
                sector=Sector.TELECOM,
                downgrade_notches=2,
                duration_days=5,
            ),
        ),
    ),
)


def _run_one_stress(
    args: tuple[str, str, tuple[MarketShock, ...], SimulationConfig],
) -> StressScenarioResult:
    name, desc, shocks, base_cfg = args
    scenario_cfg = replace(base_cfg, shocks=shocks)
    res = Orchestrator(scenario_cfg).run()
    m = compute_simulation_metrics(res)
    cures_done = sum(1 for tr in res.drift_transitions if tr.cause == "CURED")
    return StressScenarioResult(
        name=name,
        description=desc,
        passive_episodes=m.passive_breaches,
        eod_client_days=m.passive_breach_client_days,
        cures_completed=cures_done,
        unresolvable_breaches=m.unresolvable_breaches,
        unresolvable_causes=m.unresolvable_by_cause,
        gate_allowed_breaches=m.gate_allowed_breaches,
        oracle_disagreements=m.oracle_classification_disagreements,
        runtime_seconds=str(m.runtime_seconds),
    )


def run_stress_suite(
    base_cfg: SimulationConfig, parallel: bool = True
) -> list[StressScenarioResult]:
    """Execute all named stress scenarios deterministically and return ordered results."""
    tasks = [(name, desc, shocks, base_cfg) for name, desc, shocks in STRESS_SCENARIOS]
    if parallel and len(tasks) > 1:
        workers = min(len(tasks), os.cpu_count() or 1)
        with ProcessPoolExecutor(max_workers=workers) as pool:
            return list(pool.map(_run_one_stress, tasks))
    return [_run_one_stress(t) for t in tasks]


def format_stress_table(results: Sequence[StressScenarioResult]) -> str:
    """Format stress results as a fixed-width console table."""
    header = (
        f"{'Scenario':28s} | {'Passive':>7s} | {'ClientDays':>10s} | {'Cured':>6s} "
        f"| {'Unres':>6s} | {'GateBreach':>10s} | {'Time(s)':>7s} | Unresolvable Causes"
    )
    sep = "-" * len(header)
    rows = [header, sep]
    for r in results:
        causes = (
            ", ".join(f"{k}:{v}" for k, v in sorted(r.unresolvable_causes.items()))
            if r.unresolvable_causes
            else "none"
        )
        rows.append(
            f"{r.name:28s} | {r.passive_episodes:7d} | {r.eod_client_days:10d} "
            f"| {r.cures_completed:6d} | {r.unresolvable_breaches:6d} "
            f"| {r.gate_allowed_breaches:10d} | {r.runtime_seconds:>7s} | {causes}"
        )
    return "\n".join(rows)
