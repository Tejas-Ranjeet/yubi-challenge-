"""Unit tests for integer money, round-half-up fees, cross-multiplication, and hashing."""

from __future__ import annotations

from decimal import Decimal

from src.domain.money import canonical_decimal, compute_fee_paise, within_bps_cap


def test_fee_paise_round_half_up() -> None:
    """Verify exact round-half-up fee arithmetic: (notional * fee_bps + 5000) // 10000."""
    assert compute_fee_paise(100_000, 5) == 50
    assert compute_fee_paise(1_000, 5) == 1  # 5000 + 5000 // 10000 = 1 (exact half rounds up)
    assert compute_fee_paise(999, 5) == 0  # 4995 + 5000 // 10000 = 0
    assert compute_fee_paise(100_000, 0) == 0


def test_within_bps_cap_exact_cross_multiplication() -> None:
    """Verify inclusive <= cap check via exact cross-multiplication without floats."""
    assert within_bps_cap(2_000_000, 10_000_000, 2000) is True
    assert within_bps_cap(2_000_001, 10_000_000, 2000) is False
    assert within_bps_cap(0, 0, 2000) is True
    assert within_bps_cap(1, 0, 2000) is False


def test_canonical_decimal_formatting() -> None:
    """Verify canonical Decimal formatting avoids scientific notation and trailing zero drift."""
    assert canonical_decimal(Decimal("0")) == "0"
    assert canonical_decimal(Decimal("-0.000")) == "0"
    assert canonical_decimal(Decimal("0.1000")) == "0.1"
    assert canonical_decimal(Decimal("100.00")) == "100"
    assert canonical_decimal(Decimal("1E+3")) == "1000"
