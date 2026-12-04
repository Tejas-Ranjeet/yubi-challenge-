"""Data-driven compliance rule set configuration and version metadata."""

from __future__ import annotations

from dataclasses import dataclass, field

from src.domain.models import Rating, RiskProfile


@dataclass(frozen=True)
class RuleSetConfig:
    """Versioned, data-driven compliance policy configuration.

    R0 (validity) and R2 (non-negative cash / no shorting) are structural ledger laws
    and cannot be disabled. R1, R3, R4, R5, and R6 are configurable for baseline comparison.
    """

    rule_set_version: str = "v1.0.0"
    fee_bps: int = 5
    cure_deadline_offset_days: int = 1
    cure_exempt_from_turnover_cap: bool = False
    enable_r1_restricted: bool = True
    enable_r3_liquidity_turnover: bool = True
    enable_r4_rating: bool = True
    enable_r5_concentration: bool = True
    enable_r6_cure_freeze: bool = True
    enable_lowest_bucket_cap: bool = False
    max_lowest_bucket_weight_bps: int = 200
    lowest_bucket_ratings: frozenset[Rating] = field(
        default_factory=lambda: frozenset({Rating.BB, Rating.BB_MINUS})
    )
    profile_allowed_ratings: dict[RiskProfile, frozenset[Rating]] = field(
        default_factory=lambda: {
            RiskProfile.CONSERVATIVE: frozenset(
                {Rating.AAA, Rating.AA_PLUS, Rating.AA, Rating.AA_MINUS}
            ),
            RiskProfile.MODERATE: frozenset(
                {
                    Rating.AAA,
                    Rating.AA_PLUS,
                    Rating.AA,
                    Rating.AA_MINUS,
                    Rating.A_PLUS,
                    Rating.A,
                    Rating.A_MINUS,
                    Rating.BBB_PLUS,
                    Rating.BBB,
                }
            ),
            RiskProfile.AGGRESSIVE: frozenset(
                {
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
                }
            ),
        }
    )
    sub_ig_ratings: frozenset[Rating] = field(
        default_factory=lambda: frozenset({Rating.BB_PLUS, Rating.BB, Rating.BB_MINUS})
    )

    @classmethod
    def baseline_r1_to_r6_disabled(cls, fee_bps: int = 5) -> RuleSetConfig:
        """Return baseline config keeping R0/R2 active and disabling R1-R6 via the same gate."""
        return cls(
            rule_set_version="baseline-no-r1-r6",
            fee_bps=fee_bps,
            enable_r1_restricted=False,
            enable_r3_liquidity_turnover=False,
            enable_r4_rating=False,
            enable_r5_concentration=False,
            enable_r6_cure_freeze=False,
            enable_lowest_bucket_cap=False,
        )
