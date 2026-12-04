"""Unit tests for day-count conventions, accrued interest, and discounted cash-flow pricing."""

from __future__ import annotations

from decimal import ROUND_HALF_UP, Decimal

import pytest

from src.domain.models import DayCountConvention
from src.market.calendar import accrued_interest_paise, year_fraction
from src.market.pricing import price_bond
from tests.conftest import make_bond


def test_day_count_year_fractions() -> None:
    """ACT/365 and 30/360 fractions match fixed-income conventions."""
    assert year_fraction(0, 365, DayCountConvention.ACT_365) == Decimal("1")
    assert year_fraction(0, 180, DayCountConvention.THIRTY_360) == Decimal("0.5")


def test_accrued_interest_and_par_pricing() -> None:
    """Par coupon bond priced at YTM == coupon on coupon date prices cleanly near par."""
    accrued = accrued_interest_paise(
        par_value_paise=100_000,
        coupon_bps=800,
        coupon_freq=2,
        last_coupon_day=0,
        settlement_day=0,
        next_coupon_day=182,
        convention=DayCountConvention.ACT_365,
    )
    assert accrued == 0

    bond = make_bond("B_PAR", coupon_bps=800, coupon_freq=2, issue_day=0, maturity_day=504)
    quote = price_bond(bond, Decimal("800"), current_day=0)
    assert quote.dirty_price_paise == quote.clean_price_paise + quote.accrued_interest_paise
    assert quote.modified_duration > Decimal("0")
    assert 98_000 <= quote.clean_price_paise <= 102_000


def test_known_answer_par_at_coupon_yield_monotonicity_and_zero_coupon() -> None:
    """Known-answer tests: exact par when y==c, price strictly falls with yield, ZCB formula."""
    # 1. Par pricing on exact coupon grid (30/360 semi-annual 2y, ACT/365 annual 2y)
    b_par_360 = make_bond(
        "PAR_360",
        coupon_bps=800,
        coupon_freq=2,
        issue_day=0,
        maturity_day=720,
        par_value_paise=100_000,
        day_count=DayCountConvention.THIRTY_360,
    )
    q_par_360 = price_bond(b_par_360, Decimal("800"), current_day=0)
    assert q_par_360.accrued_interest_paise == 0
    assert q_par_360.clean_price_paise == 100_000

    b_par_365 = make_bond(
        "PAR_365",
        coupon_bps=750,
        coupon_freq=1,
        issue_day=0,
        maturity_day=730,
        par_value_paise=100_000,
        day_count=DayCountConvention.ACT_365,
    )
    q_par_365 = price_bond(b_par_365, Decimal("750"), current_day=0)
    assert q_par_365.accrued_interest_paise == 0
    assert q_par_365.clean_price_paise == 100_000

    # 2. Price strictly decreases as yield increases
    p_low_y = price_bond(b_par_360, Decimal("600"), current_day=0).dirty_price_paise
    p_mid_y = price_bond(b_par_360, Decimal("800"), current_day=0).dirty_price_paise
    p_high_y = price_bond(b_par_360, Decimal("1000"), current_day=0).dirty_price_paise
    assert p_low_y > p_mid_y > p_high_y

    # 3. Zero-coupon closed-form price: par / (1 + y)^T
    b_zcb = make_bond(
        "ZCB",
        coupon_bps=0,
        coupon_freq=1,
        issue_day=0,
        maturity_day=730,
        par_value_paise=100_000,
        day_count=DayCountConvention.ACT_365,
    )
    q_zcb = price_bond(b_zcb, Decimal("800"), current_day=0)
    # Closed form: 100_000 / (1.08^2) = 100_000 / 1.1664 = 85_733.88 -> 85_734 paise
    expected_zcb = int(
        (Decimal("100000") / (Decimal("1.08") ** 2)).quantize(Decimal("1"), rounding=ROUND_HALF_UP)
    )
    assert q_zcb.accrued_interest_paise == 0
    assert q_zcb.clean_price_paise == expected_zcb
    assert q_zcb.dirty_price_paise == expected_zcb


def test_negative_yield_pricing_and_domain_bound_error() -> None:
    """Negative yields above -100% price above par cleanly; <= -100% periodic raises ValueError."""
    b = make_bond(
        "NEG_B",
        coupon_bps=0,
        coupon_freq=1,
        issue_day=0,
        maturity_day=365,
        par_value_paise=100_000,
        day_count=DayCountConvention.ACT_365,
    )
    q_neg = price_bond(b, Decimal("-200"), current_day=0)
    assert q_neg.dirty_price_paise > 100_000

    with pytest.raises(ValueError):
        price_bond(b, Decimal("-10000"), current_day=0)
