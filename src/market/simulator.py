"""Full synthetic Indian corporate bond market simulator."""

from __future__ import annotations

import random
from collections.abc import Sequence
from dataclasses import dataclass, replace
from decimal import ROUND_HALF_UP, Decimal, localcontext

from src.domain.models import (
    Bond,
    BondStatus,
    DayCountConvention,
    MarketShock,
    Rating,
    ReasonCode,
    Sector,
    ShockType,
)
from src.domain.money import BPS_DENOMINATOR
from src.market.calendar import (
    generate_coupon_schedule,
    trading_day_to_calendar_day,
)
from src.market.migration import RatingMigrationEngine
from src.market.pricing import price_bond
from src.market.rates import VasicekRateModel, base_credit_spread_bps

_NORMAL_DRAW_SCALE = 10**9


def _decimal_standard_normal(rng: random.Random) -> Decimal:
    """Draw an approximate N(0, 1) variate purely in Decimal (sum of 12 U[0,1) - 6)."""
    total = sum(
        (Decimal(rng.randrange(_NORMAL_DRAW_SCALE)) for _ in range(12)),
        Decimal("0"),
    )
    return (total / Decimal(_NORMAL_DRAW_SCALE)) - Decimal("6")


_UNIVERSE_RATINGS: tuple[Rating, ...] = (
    Rating.AAA,
    Rating.AA_PLUS,
    Rating.AA,
    Rating.AA_MINUS,
    Rating.A_PLUS,
    Rating.A,
    Rating.A_MINUS,
    Rating.BBB_PLUS,
    Rating.BBB,
    Rating.BBB_MINUS,
    Rating.BB_PLUS,
    Rating.BB,
)


@dataclass(frozen=True)
class CorporateActionEvent:
    """Scheduled coupon payout or maturity redemption emitted on trading day."""

    day: int
    bond_id: str
    event_kind: str
    cash_per_unit_paise: int


@dataclass(frozen=True)
class MarketStepResult:
    """Output of advancing the market simulator by one trading day."""

    day: int
    base_rate_bps: Decimal
    corporate_actions: tuple[CorporateActionEvent, ...]


class MarketSimulator:
    """Deterministic Indian corporate bond market generator and daily stepper."""

    def __init__(
        self,
        seed: int,
        num_bonds: int = 50,
        horizon_days: int = 504,
        shocks: Sequence[MarketShock] = (),
        external_bonds: Sequence[Bond] | None = None,
    ) -> None:
        if num_bonds < 0:
            raise ValueError(f"num_bonds must be non-negative, got {num_bonds}")
        self._seed = seed
        self._rng = random.Random(seed)
        self._horizon_days = horizon_days
        self._shocks = tuple(shocks)
        self._rate_model = VasicekRateModel()
        self._migration = RatingMigrationEngine()

        if external_bonds is not None:
            self._bonds: dict[str, Bond] = {b.bond_id: replace(b) for b in external_bonds}
        else:
            self._bonds = self._generate_universe(num_bonds)

        self._base_volume_limits: dict[str, int] = {
            bid: bond.daily_volume_limit for bid, bond in self._bonds.items()
        }
        self._idiosyncratic_spread_bps: dict[str, Decimal] = {
            bid: Decimal(self._rng.randint(-15, 25)) for bid in self._bonds
        }
        self._coupon_schedules: dict[str, tuple[int, ...]] = {
            bid: (
                generate_coupon_schedule(
                    bond.issue_day, bond.maturity_day, bond.coupon_freq, bond.day_count
                )
                if bond.coupon_bps > 0 and bond.maturity_day > bond.issue_day
                else ()
            )
            for bid, bond in self._bonds.items()
        }
        self._paid_coupon_days: dict[str, set[int]] = {bid: set() for bid in self._bonds}
        self._redeemed_bonds: set[str] = set()

        # Price day 0 initially so snapshots before step_day(0) are consistent
        self._reprice_all(cal_day=0)

    def _generate_universe(self, num_bonds: int) -> dict[str, Bond]:
        """Generate N Indian-style corporate bonds deterministically across ratings and sectors."""
        if num_bonds == 0:
            return {}

        sectors = tuple(Sector)
        num_illiquid = max(2, num_bonds // 10) if num_bonds >= 10 else max(0, num_bonds // 5)
        illiquid_indices = set(range(num_bonds - num_illiquid, num_bonds))
        num_issuers = max(6, num_bonds // 2)

        bonds: dict[str, Bond] = {}
        for idx in range(num_bonds):
            bond_id = f"INDBOND_{idx + 1:03d}"
            issuer_id = f"ISSUER_{(idx % num_issuers) + 1:02d}"
            sector = sectors[idx % len(sectors)]
            rating = _UNIVERSE_RATINGS[idx % len(_UNIVERSE_RATINGS)]
            is_illiquid = idx in illiquid_indices

            maturity_years = 1 + (idx % 10)
            convention = (
                DayCountConvention.ACT_365 if idx % 3 != 0 else DayCountConvention.THIRTY_360
            )
            year_days = 365 if convention == DayCountConvention.ACT_365 else 360
            maturity_day = maturity_years * year_days
            coupon_freq = 2 if idx % 4 != 0 else 1

            spread = base_credit_spread_bps(rating)
            illiq_premium = Decimal("95") if is_illiquid else Decimal("0")
            coupon_bps = int((Decimal("650") + spread + illiq_premium).quantize(Decimal("1")))
            liquidity_cost_bps = (
                self._rng.randint(150, 320) if is_illiquid else self._rng.randint(5, 25)
            )
            daily_vol = self._rng.randint(5, 15) if is_illiquid else self._rng.randint(250, 900)

            bonds[bond_id] = Bond(
                bond_id=bond_id,
                issuer_id=issuer_id,
                sector=sector,
                rating=rating,
                coupon_bps=coupon_bps,
                coupon_freq=coupon_freq,
                issue_day=0,
                maturity_day=maturity_day,
                par_value_paise=100_000,
                day_count=convention,
                is_illiquid=is_illiquid,
                liquidity_cost_bps=liquidity_cost_bps,
                daily_volume_limit=daily_vol,
                clean_price_paise=100_000,
                accrued_interest_paise=0,
                dirty_price_paise=100_000,
                ytm_bps=Decimal(coupon_bps),
                modified_duration=Decimal("1.0"),
                status=BondStatus.ACTIVE,
                globally_restricted=False,
            )
        return bonds

    @property
    def bonds(self) -> dict[str, Bond]:
        """Current bond universe state keyed by bond_id."""
        return self._bonds

    @property
    def base_rate_bps(self) -> Decimal:
        """Current short-term benchmark rate in basis points."""
        return self._rate_model.rate_bps

    def _active_shocks(self, day: int) -> list[MarketShock]:
        return [s for s in self._shocks if s.day <= day < s.day + max(1, s.duration_days)]

    def _reprice_all(self, cal_day: int) -> None:
        with localcontext() as ctx:
            ctx.prec = 28
            for bid, bond in self._bonds.items():
                if bond.status == BondStatus.DEFAULTED:
                    bond.clean_price_paise = 35_000
                    bond.accrued_interest_paise = 0
                    bond.dirty_price_paise = 35_000
                    bond.ytm_bps = None
                    bond.modified_duration = Decimal("0")
                    continue
                if bond.status == BondStatus.MATURED or cal_day >= bond.maturity_day:
                    bond.status = BondStatus.MATURED
                    bond.clean_price_paise = 0
                    bond.accrued_interest_paise = 0
                    bond.dirty_price_paise = 0
                    bond.modified_duration = Decimal("0")
                    continue

                illiq_spread = Decimal("95") if bond.is_illiquid else Decimal("0")
                ytm_bps = max(
                    Decimal("100"),
                    self._rate_model.rate_bps
                    + base_credit_spread_bps(bond.rating)
                    + illiq_spread
                    + self._idiosyncratic_spread_bps.get(bid, Decimal("0")),
                ).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)

                quote = price_bond(
                    bond,
                    ytm_bps,
                    cal_day,
                    schedule=self._coupon_schedules.get(bid),
                )
                bond.ytm_bps = ytm_bps
                bond.clean_price_paise = quote.clean_price_paise
                bond.accrued_interest_paise = quote.accrued_interest_paise
                bond.dirty_price_paise = quote.dirty_price_paise
                bond.modified_duration = quote.modified_duration

    def step_day(self, day: int) -> MarketStepResult:
        """Advance market state, prices, ratings, liquidity, and corporate actions for day."""
        active_shocks = self._active_shocks(day)
        rate_delta = sum(
            (Decimal(s.rate_delta_bps) for s in active_shocks if s.day == day),
            Decimal("0"),
        )
        z = _decimal_standard_normal(self._rng)
        self._rate_model.step(z, exogenous_delta_bps=rate_delta)

        cal_day = trading_day_to_calendar_day(day)
        actions: list[CorporateActionEvent] = []

        for bid in sorted(self._bonds):
            bond = self._bonds[bid]
            # Restore baseline liquidity, then apply any active liquidity freeze shock
            if bond.status == BondStatus.ACTIVE:
                vol_limit = self._base_volume_limits[bid]
                for shock in active_shocks:
                    if shock.shock_type == ShockType.LIQUIDITY_FREEZE and (
                        shock.sector is None or shock.sector == bond.sector
                    ):
                        vol_limit = (vol_limit * shock.liquidity_multiplier_bps) // BPS_DENOMINATOR
                bond.daily_volume_limit = max(0, vol_limit)

            # Check maturity redemption before coupons
            if (
                bond.status == BondStatus.ACTIVE
                and cal_day >= bond.maturity_day
                and bid not in self._redeemed_bonds
            ):
                if bond.coupon_bps > 0:
                    for c_day in self._coupon_schedules[bid]:
                        if c_day <= cal_day and c_day not in self._paid_coupon_days[bid]:
                            self._paid_coupon_days[bid].add(c_day)
                            cpn = int(
                                (
                                    Decimal(bond.par_value_paise)
                                    * Decimal(bond.coupon_bps)
                                    / Decimal(BPS_DENOMINATOR * bond.coupon_freq)
                                ).quantize(Decimal("1"), rounding=ROUND_HALF_UP)
                            )
                            actions.append(
                                CorporateActionEvent(
                                    day=day,
                                    bond_id=bid,
                                    event_kind=ReasonCode.COUPON_PAID.value,
                                    cash_per_unit_paise=cpn,
                                )
                            )
                self._redeemed_bonds.add(bid)
                bond.status = BondStatus.MATURED
                bond.daily_volume_limit = 0
                actions.append(
                    CorporateActionEvent(
                        day=day,
                        bond_id=bid,
                        event_kind=ReasonCode.MATURITY_REDEEMED.value,
                        cash_per_unit_paise=bond.par_value_paise,
                    )
                )
                continue

            if bond.status != BondStatus.ACTIVE:
                continue

            # Scheduled coupon payouts
            for c_day in self._coupon_schedules[bid]:
                if c_day <= cal_day and c_day not in self._paid_coupon_days[bid]:
                    self._paid_coupon_days[bid].add(c_day)
                    cpn = int(
                        (
                            Decimal(bond.par_value_paise)
                            * Decimal(bond.coupon_bps)
                            / Decimal(BPS_DENOMINATOR * bond.coupon_freq)
                        ).quantize(Decimal("1"), rounding=ROUND_HALF_UP)
                    )
                    actions.append(
                        CorporateActionEvent(
                            day=day,
                            bond_id=bid,
                            event_kind=ReasonCode.COUPON_PAID.value,
                            cash_per_unit_paise=cpn,
                        )
                    )

            # Idiosyncratic spread OU step (mean-reverts toward 0) in pure Decimal
            prev_idio = self._idiosyncratic_spread_bps.get(bid, Decimal("0"))
            idio_shock = _decimal_standard_normal(self._rng) * Decimal("2.5")
            self._idiosyncratic_spread_bps[bid] = (
                prev_idio * Decimal("0.98") + idio_shock
            ).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)

            # Markov rating migration (downgrade_notches triggers once on shock.day)
            new_rating = self._migration.step_bond_rating(bond, self._rng, active_shocks, day=day)
            if new_rating != bond.rating:
                bond.rating = new_rating
                if new_rating == Rating.D:
                    bond.status = BondStatus.DEFAULTED
                    bond.daily_volume_limit = 0

        self._reprice_all(cal_day)
        return MarketStepResult(
            day=day,
            base_rate_bps=self._rate_model.rate_bps,
            corporate_actions=tuple(actions),
        )
