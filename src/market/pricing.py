"""Discounted cash-flow bond pricing engine (Decimal yield -> int paise prices)."""

from __future__ import annotations

from bisect import bisect_right
from dataclasses import dataclass
from decimal import ROUND_HALF_UP, Decimal, localcontext

from src.domain.models import Bond, BondStatus
from src.domain.money import BPS_DENOMINATOR
from src.market.calendar import (
    accrued_interest_paise,
    convention_year_days,
    generate_coupon_schedule,
    year_fraction,
)


@dataclass(frozen=True)
class BondPriceQuote:
    """Clean, accrued, dirty prices in paise and modified duration."""

    clean_price_paise: int
    accrued_interest_paise: int
    dirty_price_paise: int
    modified_duration: Decimal


def _discount_factor(base: Decimal, ln_base: Decimal | None, periods_remaining: Decimal) -> Decimal:
    """Compute (1 + periodic_yield) ** (-periods_remaining) deterministically in high precision."""
    if periods_remaining == 0:
        return Decimal("1")
    int_periods = int(periods_remaining)
    if periods_remaining == Decimal(int_periods):
        return base ** (-int_periods)
    assert ln_base is not None
    return (-periods_remaining * ln_base).exp()


def price_bond(
    bond: Bond,
    ytm_bps: Decimal,
    current_day: int,
    schedule: tuple[int, ...] | None = None,
) -> BondPriceQuote:
    """Price a corporate bond from yield-to-maturity via discounted cash flows."""
    if not ytm_bps.is_finite():
        raise ValueError(f"Non-finite ytm_bps: {ytm_bps!r}")

    if bond.status == BondStatus.MATURED or current_day >= bond.maturity_day:
        return BondPriceQuote(
            clean_price_paise=0,
            accrued_interest_paise=0,
            dirty_price_paise=0,
            modified_duration=Decimal("0"),
        )

    with localcontext() as ctx:
        ctx.prec = 28
        freq = bond.coupon_freq
        periodic_yield = ytm_bps / Decimal(BPS_DENOMINATOR * freq)
        base = Decimal("1") + periodic_yield
        if base <= Decimal("0"):
            raise ValueError(f"1 + periodic_yield must be positive, got {base}")
        ln_base = base.ln()

        if bond.coupon_bps == 0:
            t_years = year_fraction(current_day, bond.maturity_day, bond.day_count)
            df = _discount_factor(base, ln_base, t_years * Decimal(freq))
            pv = Decimal(bond.par_value_paise) * df
            dirty = max(1, int(pv.quantize(Decimal("1"), rounding=ROUND_HALF_UP)))
            mod_dur = (t_years / base).quantize(Decimal("0.0001"), rounding=ROUND_HALF_UP)
            return BondPriceQuote(
                clean_price_paise=dirty,
                accrued_interest_paise=0,
                dirty_price_paise=dirty,
                modified_duration=mod_dur,
            )

        sched = (
            schedule
            if schedule is not None
            else tuple(
                generate_coupon_schedule(bond.issue_day, bond.maturity_day, freq, bond.day_count)
            )
        )
        split_idx = bisect_right(sched, current_day)
        future_dates = sched[split_idx:]
        last_coupon = sched[split_idx - 1] if split_idx > 0 else bond.issue_day
        next_coupon = future_dates[0] if future_dates else bond.maturity_day

        accrued = accrued_interest_paise(
            par_value_paise=bond.par_value_paise,
            coupon_bps=bond.coupon_bps,
            coupon_freq=freq,
            last_coupon_day=last_coupon,
            settlement_day=current_day,
            next_coupon_day=next_coupon,
            convention=bond.day_count,
        )

        std_period_days = Decimal(convention_year_days(bond.day_count)) / Decimal(freq)
        period_coupon = (
            Decimal(bond.par_value_paise)
            * Decimal(bond.coupon_bps)
            / Decimal(BPS_DENOMINATOR * freq)
        )

        pv_sum = Decimal("0")
        weighted_t_pv = Decimal("0")
        for idx, pay_day in enumerate(future_dates):
            stub_factor = Decimal("1")
            if idx == 0 and last_coupon == bond.issue_day:
                first_len = Decimal(pay_day - bond.issue_day)
                if first_len < std_period_days - Decimal("1"):
                    stub_factor = first_len / std_period_days

            cf = period_coupon * stub_factor
            if pay_day == bond.maturity_day:
                cf += Decimal(bond.par_value_paise)

            t_years = year_fraction(current_day, pay_day, bond.day_count)
            df = _discount_factor(base, ln_base, t_years * Decimal(freq))
            pv = cf * df
            pv_sum += pv
            weighted_t_pv += t_years * pv

        raw_dirty = int(pv_sum.quantize(Decimal("1"), rounding=ROUND_HALF_UP))
        clean = max(1, raw_dirty - accrued)
        dirty = clean + accrued
        macaulay = weighted_t_pv / pv_sum if pv_sum > Decimal("0") else Decimal("0")
        mod_dur = (macaulay / base).quantize(Decimal("0.0001"), rounding=ROUND_HALF_UP)
        return BondPriceQuote(
            clean_price_paise=clean,
            accrued_interest_paise=accrued,
            dirty_price_paise=dirty,
            modified_duration=mod_dur,
        )
