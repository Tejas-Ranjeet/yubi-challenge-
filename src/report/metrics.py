"""Quantitative portfolio, risk, compliance, and latency metrics."""

from __future__ import annotations

from dataclasses import dataclass
from decimal import ROUND_HALF_UP, Decimal, localcontext

from src.domain.models import AuditEventType, DecisionType, RiskProfile
from src.engine.orchestrator import SimulationResult

_TRADING_DAYS_YEAR = Decimal("252")


@dataclass(frozen=True)
class ClientMetrics:
    """Measured return, risk, drawdown, and turnover metrics for one client account."""

    client_id: str
    risk_profile: RiskProfile
    initial_nav_paise: int
    final_nav_paise: int
    total_return_pct: Decimal
    annualized_vol_pct: Decimal
    sharpe: Decimal
    max_drawdown_pct: Decimal
    turnover_pct: Decimal


@dataclass(frozen=True)
class SimulationMetrics:
    """Measured quantitative performance and compliance metrics for one run."""

    seed: int
    gate_allowed_breaches: int
    oracle_breaches: int
    oracle_classification_disagreements: int
    passive_breaches: int
    passive_breach_client_days: int
    passive_by_cause: dict[str, int]
    unresolvable_breaches: int
    unresolvable_by_cause: dict[str, int]
    mean_time_to_cure_days: Decimal
    p50_time_to_cure_days: Decimal
    max_time_to_cure_days: int
    total_proposals: int
    approved_proposals: int
    rejected_proposals: int
    rejections_by_reason: dict[str, int]
    gate_latency_p50_us: Decimal
    gate_latency_p95_us: Decimal
    gate_latency_p99_us: Decimal
    gate_throughput_decisions_per_sec: Decimal
    end_to_end_decisions_per_sec: Decimal
    portfolio_total_return_pct: Decimal
    portfolio_annualized_vol_pct: Decimal
    portfolio_sharpe: Decimal
    portfolio_max_drawdown_pct: Decimal
    mean_client_turnover_pct: Decimal
    runtime_seconds: Decimal
    client_metrics: tuple[ClientMetrics, ...]


def _percentile_sorted_int(sorted_vals: list[int], pct: int) -> Decimal:
    if not sorted_vals:
        return Decimal("0")
    idx = (len(sorted_vals) - 1) * pct / 100.0
    lo = int(idx)
    hi = min(len(sorted_vals) - 1, lo + 1)
    frac = Decimal(str(idx - lo))
    val = Decimal(sorted_vals[lo]) * (Decimal("1") - frac) + Decimal(sorted_vals[hi]) * frac
    return val


def _series_risk_metrics(nav_series: list[int]) -> tuple[Decimal, Decimal, Decimal, Decimal]:
    """Compute (total_return_pct, ann_vol_pct, sharpe_rf0, max_drawdown_pct) in Decimal."""
    if len(nav_series) < 2 or nav_series[0] <= 0:
        return Decimal("0"), Decimal("0"), Decimal("0"), Decimal("0")

    with localcontext() as ctx:
        ctx.prec = 28
        init_nav = Decimal(nav_series[0])
        final_nav = Decimal(nav_series[-1])
        total_ret_pct = ((final_nav - init_nav) / init_nav) * Decimal("100")

        daily_rets: list[Decimal] = []
        peak = nav_series[0]
        max_dd = Decimal("0")
        for idx, nav in enumerate(nav_series):
            if nav > peak:
                peak = nav
            if peak > 0:
                dd = Decimal(peak - nav) / Decimal(peak)
                if dd > max_dd:
                    max_dd = dd
            if idx > 0 and nav_series[idx - 1] > 0:
                prev = Decimal(nav_series[idx - 1])
                daily_rets.append((Decimal(nav) - prev) / prev)

        if len(daily_rets) < 2:
            return (
                total_ret_pct.quantize(Decimal("0.0001"), rounding=ROUND_HALF_UP),
                Decimal("0"),
                Decimal("0"),
                (max_dd * Decimal("100")).quantize(Decimal("0.0001"), rounding=ROUND_HALF_UP),
            )

        n = Decimal(len(daily_rets))
        mean_r = sum(daily_rets, Decimal("0")) / n
        var_r = sum(((r - mean_r) ** 2 for r in daily_rets), Decimal("0")) / (n - Decimal("1"))
        std_r = var_r.sqrt() if var_r > 0 else Decimal("0")

        sqrt_year = _TRADING_DAYS_YEAR.sqrt()
        ann_ret = mean_r * _TRADING_DAYS_YEAR
        ann_vol = std_r * sqrt_year
        sharpe = (ann_ret / ann_vol) if ann_vol > 0 else Decimal("0")

        return (
            total_ret_pct.quantize(Decimal("0.0001"), rounding=ROUND_HALF_UP),
            (ann_vol * Decimal("100")).quantize(Decimal("0.0001"), rounding=ROUND_HALF_UP),
            sharpe.quantize(Decimal("0.0001"), rounding=ROUND_HALF_UP),
            (max_dd * Decimal("100")).quantize(Decimal("0.0001"), rounding=ROUND_HALF_UP),
        )


def compute_simulation_metrics(result: SimulationResult) -> SimulationMetrics:
    """Compute exact quantitative metrics from a completed SimulationResult."""
    rejections_by_reason: dict[str, int] = {}
    client_notional_sum: dict[str, int] = {cid: 0 for cid in result.initial_clients}
    approved_count = 0
    rejected_count = 0

    for dec in result.decisions:
        if dec.decision == DecisionType.APPROVE:
            approved_count += 1
            if dec.trade is not None:
                client_notional_sum[dec.client_id] = (
                    client_notional_sum.get(dec.client_id, 0) + dec.trade.notional_paise
                )
        else:
            rejected_count += 1
            key = dec.reason_code.value
            rejections_by_reason[key] = rejections_by_reason.get(key, 0) + 1

    passive_by_cause: dict[str, int] = {}
    unresolvable_by_cause: dict[str, int] = {}
    for entry in result.audit_log.entries:
        if entry.event_type == AuditEventType.CURE_FLAG:
            cause = entry.cause or "UNKNOWN"
            passive_by_cause[cause] = passive_by_cause.get(cause, 0) + 1
        elif entry.event_type == AuditEventType.UNRESOLVABLE_BREACH:
            cause = entry.cause or "UNKNOWN"
            unresolvable_by_cause[cause] = unresolvable_by_cause.get(cause, 0) + 1

    passive_client_days = sum(t.clients_in_breach for t in result.daily_telemetry)

    sorted_cures = sorted(result.cure_durations_days)
    if sorted_cures:
        mean_cure = (Decimal(sum(sorted_cures)) / Decimal(len(sorted_cures))).quantize(
            Decimal("0.01"), rounding=ROUND_HALF_UP
        )
        p50_cure = _percentile_sorted_int(sorted_cures, 50).quantize(
            Decimal("0.01"), rounding=ROUND_HALF_UP
        )
        max_cure = sorted_cures[-1]
    else:
        mean_cure = Decimal("0")
        p50_cure = Decimal("0")
        max_cure = 0

    sorted_lat = sorted(result.gate_latencies_ns)
    ns_to_us = Decimal("1000")
    p50_us = (_percentile_sorted_int(sorted_lat, 50) / ns_to_us).quantize(
        Decimal("0.01"), rounding=ROUND_HALF_UP
    )
    p95_us = (_percentile_sorted_int(sorted_lat, 95) / ns_to_us).quantize(
        Decimal("0.01"), rounding=ROUND_HALF_UP
    )
    p99_us = (_percentile_sorted_int(sorted_lat, 99) / ns_to_us).quantize(
        Decimal("0.01"), rounding=ROUND_HALF_UP
    )

    total_decisions = len(result.decisions)
    gate_total_sec = Decimal(sum(sorted_lat)) / Decimal("1000000000")
    gate_tps = (
        (Decimal(total_decisions) / gate_total_sec).quantize(Decimal("0.1"), rounding=ROUND_HALF_UP)
        if gate_total_sec > 0
        else Decimal("0")
    )
    wall_sec = Decimal(str(result.total_runtime_seconds))
    e2e_tps = (
        (Decimal(total_decisions) / wall_sec).quantize(Decimal("0.1"), rounding=ROUND_HALF_UP)
        if wall_sec > 0
        else Decimal("0")
    )

    client_metrics_list: list[ClientMetrics] = []
    turnover_sum_pct = Decimal("0")
    for cid in sorted(result.initial_clients):
        init_c = result.initial_clients[cid]
        navs = [init_c.initial_cash_paise, *result.daily_nav_history.get(cid, [])]
        ret_pct, vol_pct, sharpe, mdd_pct = _series_risk_metrics(navs)
        mean_nav = Decimal(sum(navs)) / Decimal(len(navs)) if navs else Decimal("1")
        turn_pct = (
            (Decimal(client_notional_sum.get(cid, 0)) / mean_nav) * Decimal("100")
            if mean_nav > 0
            else Decimal("0")
        ).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)
        turnover_sum_pct += turn_pct
        client_metrics_list.append(
            ClientMetrics(
                client_id=cid,
                risk_profile=init_c.risk_profile,
                initial_nav_paise=navs[0],
                final_nav_paise=navs[-1],
                total_return_pct=ret_pct,
                annualized_vol_pct=vol_pct,
                sharpe=sharpe,
                max_drawdown_pct=mdd_pct,
                turnover_pct=turn_pct,
            )
        )

    agg_init = sum(c.initial_cash_paise for c in result.initial_clients.values())
    agg_series = [agg_init, *(t.total_nav_paise for t in result.daily_telemetry)]
    p_ret, p_vol, p_sharpe, p_mdd = _series_risk_metrics(agg_series)
    mean_turn = (
        (turnover_sum_pct / Decimal(len(client_metrics_list))).quantize(
            Decimal("0.01"), rounding=ROUND_HALF_UP
        )
        if client_metrics_list
        else Decimal("0")
    )

    oracle_breaches = (
        result.oracle_report.gate_allowed_breaches
        if result.oracle_report is not None
        else result.gate_allowed_breaches
    )
    oracle_disagree = (
        result.oracle_report.classification_disagreements if result.oracle_report is not None else 0
    )

    return SimulationMetrics(
        seed=result.config.seed,
        gate_allowed_breaches=result.gate_allowed_breaches,
        oracle_breaches=oracle_breaches,
        oracle_classification_disagreements=oracle_disagree,
        passive_breaches=result.passive_breaches_count,
        passive_breach_client_days=passive_client_days,
        passive_by_cause=passive_by_cause,
        unresolvable_breaches=result.unresolvable_breaches_count,
        unresolvable_by_cause=unresolvable_by_cause,
        mean_time_to_cure_days=mean_cure,
        p50_time_to_cure_days=p50_cure,
        max_time_to_cure_days=max_cure,
        total_proposals=total_decisions,
        approved_proposals=approved_count,
        rejected_proposals=rejected_count,
        rejections_by_reason=dict(sorted(rejections_by_reason.items())),
        gate_latency_p50_us=p50_us,
        gate_latency_p95_us=p95_us,
        gate_latency_p99_us=p99_us,
        gate_throughput_decisions_per_sec=gate_tps,
        end_to_end_decisions_per_sec=e2e_tps,
        portfolio_total_return_pct=p_ret,
        portfolio_annualized_vol_pct=p_vol,
        portfolio_sharpe=p_sharpe,
        portfolio_max_drawdown_pct=p_mdd,
        mean_client_turnover_pct=mean_turn,
        runtime_seconds=wall_sec.quantize(Decimal("0.001"), rounding=ROUND_HALF_UP),
        client_metrics=tuple(client_metrics_list),
    )
