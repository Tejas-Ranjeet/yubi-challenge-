"""Vasicek base-rate process and credit spread dynamics."""

from __future__ import annotations

from decimal import ROUND_HALF_UP, Decimal, localcontext

from src.domain.models import Rating
from src.market.calendar import TRADING_DAYS_PER_YEAR

_RATING_SPREAD_BPS: dict[Rating, Decimal] = {
    Rating.AAA: Decimal("45"),
    Rating.AA_PLUS: Decimal("70"),
    Rating.AA: Decimal("95"),
    Rating.AA_MINUS: Decimal("125"),
    Rating.A_PLUS: Decimal("165"),
    Rating.A: Decimal("205"),
    Rating.A_MINUS: Decimal("250"),
    Rating.BBB_PLUS: Decimal("310"),
    Rating.BBB: Decimal("375"),
    Rating.BBB_MINUS: Decimal("450"),
    Rating.BB_PLUS: Decimal("620"),
    Rating.BB: Decimal("780"),
    Rating.BB_MINUS: Decimal("950"),
    Rating.D: Decimal("2500"),
}


class VasicekRateModel:
    """Mean-reverting Ornstein-Uhlenbeck / Vasicek interest rate simulator."""

    def __init__(
        self,
        initial_rate_bps: Decimal = Decimal("650"),
        long_term_mean_bps: Decimal = Decimal("675"),
        kappa: Decimal = Decimal("0.20"),
        sigma_bps: Decimal = Decimal("65"),
    ) -> None:
        self._rate_bps = initial_rate_bps
        self._theta = long_term_mean_bps
        self._kappa = kappa
        self._sigma_bps = sigma_bps
        with localcontext() as ctx:
            ctx.prec = 28
            self._dt = Decimal("1") / Decimal(TRADING_DAYS_PER_YEAR)
            self._sqrt_dt = self._dt.sqrt()

    @property
    def rate_bps(self) -> Decimal:
        """Current short-term benchmark rate in bps."""
        return self._rate_bps

    def step(self, normal_shock: Decimal, exogenous_delta_bps: Decimal = Decimal("0")) -> Decimal:
        """Advance base rate by one trading day using Decimal arithmetic."""
        with localcontext() as ctx:
            ctx.prec = 28
            drift = self._kappa * (self._theta - self._rate_bps) * self._dt
            diffusion = self._sigma_bps * self._sqrt_dt * normal_shock
            next_rate = self._rate_bps + drift + diffusion + exogenous_delta_bps
            # Floor short benchmark rate at 50 bps (0.50%) to avoid non-physical yields
            self._rate_bps = max(Decimal("50"), next_rate).quantize(
                Decimal("0.0001"), rounding=ROUND_HALF_UP
            )
        return self._rate_bps


def base_credit_spread_bps(rating: Rating) -> Decimal:
    """Return baseline credit spread in bps for a given credit rating tier."""
    return _RATING_SPREAD_BPS[rating]
