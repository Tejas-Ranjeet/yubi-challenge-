"""Markov rating migration engine with explicit Decimal transition matrix and shock support."""

from __future__ import annotations

import random
from collections.abc import Mapping, Sequence
from decimal import Decimal

from src.domain.models import Bond, BondStatus, MarketShock, Rating, ShockType

_ORDERED_ACTIVE_RATINGS: tuple[Rating, ...] = (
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
    Rating.BB_MINUS,
)

# Strictly monotonically increasing daily baseline default probabilities (AAA -> BB-)
# calibrated for Indian corporate credit (~252 trading days/yr).
_DAILY_DEFAULT_PROB: dict[Rating, Decimal] = {
    Rating.AAA: Decimal("0.0000004"),
    Rating.AA_PLUS: Decimal("0.0000010"),
    Rating.AA: Decimal("0.0000020"),
    Rating.AA_MINUS: Decimal("0.0000035"),
    Rating.A_PLUS: Decimal("0.0000060"),
    Rating.A: Decimal("0.0000090"),
    Rating.A_MINUS: Decimal("0.0000130"),
    Rating.BBB_PLUS: Decimal("0.0000200"),
    Rating.BBB: Decimal("0.0000320"),
    Rating.BBB_MINUS: Decimal("0.0000500"),
    Rating.BB_PLUS: Decimal("0.0000850"),
    Rating.BB: Decimal("0.0001300"),
    Rating.BB_MINUS: Decimal("0.0002100"),
    Rating.D: Decimal("1"),
}

# Daily 1-notch upgrade probabilities
_DAILY_UP_1_PROB: dict[Rating, Decimal] = {
    Rating.AAA: Decimal("0"),
    Rating.AA_PLUS: Decimal("0.00012"),
    Rating.AA: Decimal("0.00015"),
    Rating.AA_MINUS: Decimal("0.00016"),
    Rating.A_PLUS: Decimal("0.00018"),
    Rating.A: Decimal("0.00018"),
    Rating.A_MINUS: Decimal("0.00018"),
    Rating.BBB_PLUS: Decimal("0.00018"),
    Rating.BBB: Decimal("0.00018"),
    Rating.BBB_MINUS: Decimal("0.00018"),
    Rating.BB_PLUS: Decimal("0.00016"),
    Rating.BB: Decimal("0.00016"),
    Rating.BB_MINUS: Decimal("0.00015"),
    Rating.D: Decimal("0"),
}

# Daily 1-notch and 2-notch downgrade probabilities (within active notches)
_DAILY_DOWN_1_PROB: dict[Rating, Decimal] = {
    Rating.AAA: Decimal("0.00022"),
    Rating.AA_PLUS: Decimal("0.00024"),
    Rating.AA: Decimal("0.00026"),
    Rating.AA_MINUS: Decimal("0.00028"),
    Rating.A_PLUS: Decimal("0.00032"),
    Rating.A: Decimal("0.00035"),
    Rating.A_MINUS: Decimal("0.00038"),
    Rating.BBB_PLUS: Decimal("0.00042"),
    Rating.BBB: Decimal("0.00048"),
    Rating.BBB_MINUS: Decimal("0.00055"),
    Rating.BB_PLUS: Decimal("0.00062"),
    Rating.BB: Decimal("0.00070"),
    Rating.BB_MINUS: Decimal("0"),
    Rating.D: Decimal("0"),
}

_DAILY_DOWN_2_PROB: dict[Rating, Decimal] = {
    Rating.AAA: Decimal("0.00004"),
    Rating.AA_PLUS: Decimal("0.00005"),
    Rating.AA: Decimal("0.00006"),
    Rating.AA_MINUS: Decimal("0.00007"),
    Rating.A_PLUS: Decimal("0.00008"),
    Rating.A: Decimal("0.00009"),
    Rating.A_MINUS: Decimal("0.00010"),
    Rating.BBB_PLUS: Decimal("0.00012"),
    Rating.BBB: Decimal("0.00014"),
    Rating.BBB_MINUS: Decimal("0.00016"),
    Rating.BB_PLUS: Decimal("0.00018"),
    Rating.BB: Decimal("0"),
    Rating.BB_MINUS: Decimal("0"),
    Rating.D: Decimal("0"),
}


def _build_transition_matrix() -> dict[Rating, dict[Rating, Decimal]]:
    """Construct the exact 14x14 Decimal Markov daily rating transition matrix."""
    all_ratings = (*_ORDERED_ACTIVE_RATINGS, Rating.D)
    matrix: dict[Rating, dict[Rating, Decimal]] = {}

    for row_rating in all_ratings:
        row: dict[Rating, Decimal] = {col: Decimal("0") for col in all_ratings}
        if row_rating == Rating.D:
            row[Rating.D] = Decimal("1")
            matrix[row_rating] = row
            continue

        idx = row_rating.value - 1
        p_def = _DAILY_DEFAULT_PROB[row_rating]
        p_up1 = _DAILY_UP_1_PROB[row_rating]
        p_dn1 = _DAILY_DOWN_1_PROB[row_rating]
        p_dn2 = _DAILY_DOWN_2_PROB[row_rating]

        row[Rating.D] = p_def
        if p_up1 > 0 and idx > 0:
            row[_ORDERED_ACTIVE_RATINGS[idx - 1]] = p_up1
        if p_dn1 > 0 and idx + 1 < len(_ORDERED_ACTIVE_RATINGS):
            row[_ORDERED_ACTIVE_RATINGS[idx + 1]] = p_dn1
        if p_dn2 > 0 and idx + 2 < len(_ORDERED_ACTIVE_RATINGS):
            row[_ORDERED_ACTIVE_RATINGS[idx + 2]] = p_dn2

        off_diag_sum = sum(row.values(), Decimal("0"))
        row[row_rating] = Decimal("1") - off_diag_sum
        matrix[row_rating] = row

    return matrix


DAILY_TRANSITION_MATRIX: Mapping[Rating, Mapping[Rating, Decimal]] = _build_transition_matrix()
_RNG_SCALE = 10**12


def _uniform_decimal(rng: random.Random) -> Decimal:
    """Draw a deterministic uniform Decimal in [0, 1) without using floats."""
    return Decimal(rng.randrange(_RNG_SCALE)) / Decimal(_RNG_SCALE)


class RatingMigrationEngine:
    """Simulates daily corporate bond rating transitions and default events."""

    def __init__(self, hazard_multiplier: Decimal = Decimal("1")) -> None:
        self._multiplier = hazard_multiplier

    def step_bond_rating(
        self,
        bond: Bond,
        rng: random.Random,
        active_shocks: Sequence[MarketShock],
        day: int = -1,
    ) -> Rating:
        """Compute next-day rating for a bond given Markov matrix and active shocks."""
        if bond.status != BondStatus.ACTIVE or bond.rating == Rating.D:
            return bond.rating

        idx = bond.rating.value - 1
        shock_mult = Decimal("1")
        for shock in active_shocks:
            if shock.shock_type == ShockType.SECTOR_CREDIT_EVENT and (
                shock.sector is None or shock.sector == bond.sector
            ):
                if shock.downgrade_notches > 0 and shock.day == day:
                    new_idx = min(len(_ORDERED_ACTIVE_RATINGS), idx + shock.downgrade_notches)
                    return (
                        Rating.D
                        if new_idx >= len(_ORDERED_ACTIVE_RATINGS)
                        else _ORDERED_ACTIVE_RATINGS[new_idx]
                    )
                shock_mult = Decimal("5")

        base_row = DAILY_TRANSITION_MATRIX[bond.rating]
        eff_mult = self._multiplier * shock_mult

        draw = _uniform_decimal(rng)
        cumulative = Decimal("0")
        for target_rating in (
            Rating.D,
            *_ORDERED_ACTIVE_RATINGS,
        ):
            if target_rating == bond.rating:
                continue
            prob = base_row[target_rating]
            if prob <= 0:
                continue
            scaled_prob = prob * eff_mult if target_rating.value > bond.rating.value else prob
            cumulative += scaled_prob
            if draw < cumulative:
                return target_rating

        return bond.rating
