"""Pydantic v2 schemas for validating external CSV/JSON bond, client, and shock inputs."""

from __future__ import annotations

from decimal import Decimal

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

from src.domain.models import DayCountConvention, Rating, RiskProfile, Sector, ShockType


def _parse_rating(value: object) -> Rating:
    if isinstance(value, Rating):
        return value
    if isinstance(value, str):
        key = value.strip().upper().replace("+", "_PLUS").replace("-", "_MINUS")
        try:
            return Rating[key]
        except KeyError as exc:
            raise ValueError(f"Unknown credit rating: {value!r}") from exc
    if isinstance(value, int) and not isinstance(value, bool):
        return Rating(value)
    raise ValueError(f"Invalid rating value: {value!r}")


class BondInputSchema(BaseModel):
    """Strict input validation schema for external corporate bond definitions."""

    model_config = ConfigDict(extra="forbid", strict=False)

    bond_id: str = Field(min_length=1)
    issuer_id: str = Field(min_length=1)
    sector: Sector
    rating: Rating
    coupon_bps: int = Field(ge=0, le=5000)
    coupon_freq: int = Field(ge=1, le=2)
    issue_day: int = Field(default=0, ge=0)
    maturity_day: int = Field(gt=0)
    par_value_paise: int = Field(default=100_000, gt=0)
    day_count: DayCountConvention = DayCountConvention.ACT_365
    is_illiquid: bool = False
    liquidity_cost_bps: int = Field(default=10, ge=0, le=5000)
    daily_volume_limit: int = Field(ge=0)
    ytm_bps: Decimal = Field(gt=Decimal("-5000"))
    globally_restricted: bool = False

    @field_validator("rating", mode="before")
    @classmethod
    def _validate_rating(cls, value: object) -> Rating:
        return _parse_rating(value)

    @field_validator("ytm_bps")
    @classmethod
    def _validate_finite_ytm(cls, value: Decimal) -> Decimal:
        if not value.is_finite():
            raise ValueError(f"ytm_bps must be finite, got {value!r}")
        return value

    @model_validator(mode="after")
    def _validate_dates(self) -> BondInputSchema:
        if self.maturity_day <= self.issue_day:
            raise ValueError(
                f"maturity_day ({self.maturity_day}) must exceed issue_day ({self.issue_day})"
            )
        return self


class ClientInputSchema(BaseModel):
    """Strict input validation schema for external client account definitions."""

    model_config = ConfigDict(extra="forbid", strict=False)

    client_id: str = Field(min_length=1)
    risk_profile: RiskProfile
    max_issuer_weight_bps: int = Field(ge=1, le=10_000)
    max_sector_weight_bps: int = Field(ge=1, le=10_000)
    max_sub_ig_weight_bps: int = Field(default=0, ge=0, le=10_000)
    daily_turnover_cap_bps: int = Field(ge=1, le=10_000)
    cash_paise: int = Field(ge=0)
    restricted_bonds: frozenset[str] = frozenset()

    @field_validator("restricted_bonds", mode="before")
    @classmethod
    def _parse_restricted(cls, value: object) -> frozenset[str]:
        if value is None or value == "":
            return frozenset()
        if isinstance(value, str):
            parts = [p.strip() for p in value.replace("|", ";").split(";") if p.strip()]
            return frozenset(parts)
        if isinstance(value, list | tuple | set | frozenset):
            return frozenset(str(x).strip() for x in value if str(x).strip())
        raise ValueError(f"Invalid restricted_bonds format: {value!r}")


class ShockInputSchema(BaseModel):
    """Strict input validation schema for scheduled market shock events."""

    model_config = ConfigDict(extra="forbid", strict=False)

    day: int = Field(ge=0)
    shock_type: ShockType
    sector: Sector | None = None
    rate_delta_bps: int = 0
    downgrade_notches: int = Field(default=0, ge=0, le=13)
    liquidity_multiplier_bps: int = Field(default=10_000, ge=0, le=10_000)
    duration_days: int = Field(default=1, ge=1)
