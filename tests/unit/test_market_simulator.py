"""Unit tests for Vasicek rate process, Markov rating migration, shocks, and simulator."""

from __future__ import annotations

from decimal import Decimal
from itertools import pairwise

import pytest

from src.domain.models import BondStatus, MarketShock, Rating, ReasonCode, Sector, ShockType
from src.market.migration import DAILY_TRANSITION_MATRIX
from src.market.rates import VasicekRateModel, base_credit_spread_bps
from src.market.simulator import MarketSimulator


def test_transition_matrix_sanity_and_monotonic_default() -> None:
    """Every Markov row sums exactly to 1, D is absorbing, and p(D) increases strictly."""
    for rating, row in DAILY_TRANSITION_MATRIX.items():
        assert sum(row.values(), Decimal("0")) == Decimal("1"), f"Row {rating} != 1"
        for prob in row.values():
            assert Decimal("0") <= prob <= Decimal("1")

    # D is strictly absorbing
    d_row = DAILY_TRANSITION_MATRIX[Rating.D]
    assert d_row[Rating.D] == Decimal("1")
    assert all(prob == Decimal("0") for target, prob in d_row.items() if target != Rating.D)

    # Default probability strictly increases monotonically from AAA to BB-
    active_ratings = [r for r in Rating if r != Rating.D]
    default_probs = [DAILY_TRANSITION_MATRIX[r][Rating.D] for r in active_ratings]
    for earlier, later in pairwise(default_probs):
        assert earlier < later


def test_vasicek_negative_rate_floor_and_spread_table() -> None:
    """Vasicek model enforces 50 bps floor under extreme negative shocks."""
    model = VasicekRateModel(initial_rate_bps=Decimal("200"))
    rate = model.step(Decimal("-100"), exogenous_delta_bps=Decimal("-5000"))
    assert rate == Decimal("50.0000")

    # Credit spreads monotonically widen down credit spectrum
    spreads = [base_credit_spread_bps(r) for r in Rating]
    for earlier, later in pairwise(spreads):
        assert earlier < later


def test_no_floats_in_price_or_money_paths() -> None:
    """Confirm market simulator prices and spreads contain only int paise and Decimal."""
    sim = MarketSimulator(seed=42, num_bonds=15, horizon_days=10)
    for day in range(5):
        res = sim.step_day(day)
        assert isinstance(res.base_rate_bps, Decimal)
        for bond in sim.bonds.values():
            assert isinstance(bond.clean_price_paise, int)
            assert isinstance(bond.accrued_interest_paise, int)
            assert isinstance(bond.dirty_price_paise, int)
            assert isinstance(bond.modified_duration, Decimal)
            if bond.ytm_bps is not None:
                assert isinstance(bond.ytm_bps, Decimal)


def test_multiday_credit_shock_applies_notch_jump_once() -> None:
    """Multi-day SECTOR_CREDIT_EVENT applies downgrade_notches only on shock.day."""
    shocks = (
        MarketShock(
            day=2,
            shock_type=ShockType.SECTOR_CREDIT_EVENT,
            sector=Sector.BANKING,
            downgrade_notches=1,
            duration_days=4,
        ),
    )
    sim = MarketSimulator(seed=9, num_bonds=16, horizon_days=10, shocks=shocks)
    # Pick a high-grade BANKING bond
    banking = [
        b for b in sim.bonds.values() if b.sector == Sector.BANKING and b.rating == Rating.AAA
    ]
    if not banking:
        pytest.skip("No AAA BANKING bond in small test sample")
    target = banking[0]
    target_id = target.bond_id
    sim.step_day(0)
    sim.step_day(1)
    assert sim.bonds[target_id].rating == Rating.AAA
    sim.step_day(2)
    assert sim.bonds[target_id].rating == Rating.AA_PLUS
    sim.step_day(3)
    # Should not auto-jump another notch on day 3 just from duration_days=4
    assert sim.bonds[target_id].rating in {
        Rating.AA_PLUS,
        Rating.AA,
        Rating.AAA,
        Rating.AA_MINUS,
    }


def test_market_simulator_determinism_and_universe() -> None:
    """Identical seed generates identical universe, rates, prices, and corporate actions."""
    sim_a = MarketSimulator(seed=123, num_bonds=50, horizon_days=30)
    sim_b = MarketSimulator(seed=123, num_bonds=50, horizon_days=30)
    assert len(sim_a.bonds) == 50
    assert any(b.is_illiquid for b in sim_a.bonds.values())

    for day in range(20):
        res_a = sim_a.step_day(day)
        res_b = sim_b.step_day(day)
        assert res_a == res_b


def test_market_simulator_shocks_and_coupon_events() -> None:
    """Rate spike, sector credit downgrade, liquidity freeze, and coupons trigger cleanly."""
    shocks = (
        MarketShock(day=3, shock_type=ShockType.RATE_SPIKE, rate_delta_bps=150, duration_days=1),
        MarketShock(
            day=5,
            shock_type=ShockType.SECTOR_CREDIT_EVENT,
            sector=Sector.NBFC,
            downgrade_notches=2,
            duration_days=1,
        ),
        MarketShock(
            day=7,
            shock_type=ShockType.LIQUIDITY_FREEZE,
            sector=Sector.POWER,
            liquidity_multiplier_bps=0,
            duration_days=2,
        ),
    )
    sim = MarketSimulator(seed=42, num_bonds=24, horizon_days=260, shocks=shocks)
    nbfc_initial = {bid: b.rating for bid, b in sim.bonds.items() if b.sector == Sector.NBFC}
    assert nbfc_initial

    rate_before = sim.base_rate_bps
    for day in range(4):
        sim.step_day(day)
    assert sim.base_rate_bps > rate_before + Decimal("100")

    sim.step_day(5)
    for bid, old_rating in nbfc_initial.items():
        assert sim.bonds[bid].rating.value >= min(Rating.D.value, old_rating.value + 2)

    # Liquidity freeze on day 7-8 zeroes POWER bond volumes, then restores on day 9
    sim.step_day(7)
    power_bonds = [
        b for b in sim.bonds.values() if b.sector == Sector.POWER and b.status == BondStatus.ACTIVE
    ]
    assert all(b.daily_volume_limit == 0 for b in power_bonds)
    sim.step_day(9)
    assert any(b.daily_volume_limit > 0 for b in power_bonds)

    # Stepping through 255 trading days triggers semi-annual/annual coupons
    coupons_seen = 0
    for day in range(10, 255):
        step = sim.step_day(day)
        coupons_seen += sum(
            1 for a in step.corporate_actions if a.event_kind == ReasonCode.COUPON_PAID.value
        )
    assert coupons_seen > 0
