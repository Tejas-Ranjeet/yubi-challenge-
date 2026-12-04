"""Deterministic trading calendar and fixed-income day-count conventions."""

from __future__ import annotations

from decimal import ROUND_HALF_UP, Decimal

from src.domain.models import DayCountConvention
from src.domain.money import BPS_DENOMINATOR

TRADING_DAYS_PER_YEAR = 252
CALENDAR_DAYS_ACT_365 = 365
CALENDAR_DAYS_30_360 = 360


def trading_day_to_calendar_day(trading_day: int) -> int:
    """Map sequential trading day index (252/yr) deterministically to calendar day offset."""
    if trading_day < 0:
        raise ValueError(f"trading_day must be non-negative, got {trading_day}")
    return (trading_day * CALENDAR_DAYS_ACT_365) // TRADING_DAYS_PER_YEAR


def convention_year_days(convention: DayCountConvention) -> int:
    """Return annual day-count basis (365 for ACT/365, 360 for 30/360)."""
    return (
        CALENDAR_DAYS_ACT_365 if convention == DayCountConvention.ACT_365 else CALENDAR_DAYS_30_360
    )


def year_fraction(start_day: int, end_day: int, convention: DayCountConvention) -> Decimal:
    """Compute exact day-count fraction between calendar days under ACT/365 or 30/360."""
    if end_day < start_day:
        raise ValueError(f"end_day ({end_day}) must be >= start_day ({start_day})")
    basis = convention_year_days(convention)
    return Decimal(end_day - start_day) / Decimal(basis)


def generate_coupon_schedule(
    issue_day: int,
    maturity_day: int,
    coupon_freq: int,
    convention: DayCountConvention,
) -> tuple[int, ...]:
    """Generate ascending coupon payment calendar days strictly after issue_day up to maturity."""
    if maturity_day <= issue_day:
        raise ValueError(f"maturity_day ({maturity_day}) must exceed issue_day ({issue_day})")
    if coupon_freq not in (1, 2):
        raise ValueError(f"coupon_freq must be 1 or 2, got {coupon_freq}")

    year_days = convention_year_days(convention)
    dates: list[int] = []
    step_idx = 0
    while True:
        offset = int(
            (Decimal(step_idx * year_days) / Decimal(coupon_freq)).quantize(
                Decimal("1"), rounding=ROUND_HALF_UP
            )
        )
        pay_day = maturity_day - offset
        if pay_day <= issue_day:
            break
        dates.append(pay_day)
        step_idx += 1

    dates.reverse()
    return tuple(dates)


def accrued_interest_paise(
    par_value_paise: int,
    coupon_bps: int,
    coupon_freq: int,
    last_coupon_day: int,
    settlement_day: int,
    next_coupon_day: int,
    convention: DayCountConvention,
) -> int:
    """Compute accrued coupon interest in integer paise using ROUND_HALF_UP."""
    if coupon_bps <= 0 or settlement_day <= last_coupon_day or next_coupon_day <= last_coupon_day:
        return 0
    if coupon_freq not in (1, 2):
        raise ValueError(f"coupon_freq must be 1 or 2, got {coupon_freq}")

    clamped_settle = min(settlement_day, next_coupon_day)
    accrual_fraction = Decimal(clamped_settle - last_coupon_day) / Decimal(
        next_coupon_day - last_coupon_day
    )

    period_coupon = (
        Decimal(par_value_paise) * Decimal(coupon_bps) / Decimal(BPS_DENOMINATOR * coupon_freq)
    )
    accrued = period_coupon * accrual_fraction
    return int(accrued.quantize(Decimal("1"), rounding=ROUND_HALF_UP))
