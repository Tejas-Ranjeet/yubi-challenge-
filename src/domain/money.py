"""Integer paise money arithmetic, exact cross-multiplication, and canonical formatting."""

from __future__ import annotations

from decimal import Decimal
from typing import NewType

Paise = NewType("Paise", int)
BPS_DENOMINATOR = 10_000


def compute_fee_paise(notional_paise: int, fee_bps: int) -> int:
    """Compute integer transaction fee in paise using exact round-half-up arithmetic.

    Formula: (notional_paise * fee_bps + 5_000) // 10_000.
    Guarantees deterministic integer paise results with zero floating-point drift.
    """
    if notional_paise < 0:
        raise ValueError(f"notional_paise must be non-negative, got {notional_paise}")
    if fee_bps < 0:
        raise ValueError(f"fee_bps must be non-negative, got {fee_bps}")
    return (notional_paise * fee_bps + (BPS_DENOMINATOR // 2)) // BPS_DENOMINATOR


def within_bps_cap(exposure_paise: int, nav_paise: int, cap_bps: int) -> bool:
    """Check exposure_paise * 10_000 <= cap_bps * nav_paise (inclusive boundary).

    Avoids division rounding ambiguity by cross-multiplying exact integers.
    """
    if exposure_paise < 0 or nav_paise < 0 or cap_bps < 0:
        raise ValueError(
            f"Negative value passed to within_bps_cap: "
            f"exposure={exposure_paise}, nav={nav_paise}, cap_bps={cap_bps}"
        )
    return exposure_paise * BPS_DENOMINATOR <= cap_bps * nav_paise


def canonical_decimal(value: Decimal) -> str:
    """Format a finite Decimal deterministically without exponent or trailing fractional zeros."""
    if not value.is_finite():
        raise ValueError(f"Non-finite Decimal cannot be serialized canonically: {value!r}")
    normalized = value.normalize()
    if normalized == 0:
        return "0"
    fixed = format(normalized, "f")
    if "." in fixed:
        fixed = fixed.rstrip("0").rstrip(".")
    return fixed


def format_paise_inr(paise: int) -> str:
    """Format integer paise into human-readable INR string for reporting only."""
    sign = "-" if paise < 0 else ""
    abs_p = abs(paise)
    rupees, rem = divmod(abs_p, 100)
    return f"{sign}INR {rupees:,}.{rem:02d}"
