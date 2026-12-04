"""Core fixed-income and compliance data model schemas (Phase 0 contract)."""

from __future__ import annotations

from dataclasses import dataclass, field
from decimal import Decimal
from enum import Enum, IntEnum


class Rating(IntEnum):
    """Credit rating scale ordered from highest credit quality (1) to default (14)."""

    AAA = 1
    AA_PLUS = 2
    AA = 3
    AA_MINUS = 4
    A_PLUS = 5
    A = 6
    A_MINUS = 7
    BBB_PLUS = 8
    BBB = 9
    BBB_MINUS = 10
    BB_PLUS = 11
    BB = 12
    BB_MINUS = 13
    D = 14


class DayCountConvention(str, Enum):
    """Fixed-income day-count conventions supported by the pricing engine."""

    ACT_365 = "ACT/365"
    THIRTY_360 = "30/360"


class RiskProfile(str, Enum):
    """Client investment suitability profiles."""

    CONSERVATIVE = "CONSERVATIVE"
    MODERATE = "MODERATE"
    AGGRESSIVE = "AGGRESSIVE"


class Sector(str, Enum):
    """Indian corporate bond market industry sectors."""

    BANKING = "BANKING"
    NBFC = "NBFC"
    POWER = "POWER"
    INFRA = "INFRA"
    TELECOM = "TELECOM"
    PSU = "PSU"
    MANUFACTURING = "MANUFACTURING"
    PHARMA = "PHARMA"


class BondStatus(str, Enum):
    """Lifecycle status of a bond instrument."""

    ACTIVE = "ACTIVE"
    MATURED = "MATURED"
    DEFAULTED = "DEFAULTED"


class Side(str, Enum):
    """Order/trade direction."""

    BUY = "BUY"
    SELL = "SELL"


class ComplianceState(str, Enum):
    """Daily client portfolio compliance state machine."""

    COMPLIANT = "COMPLIANT"
    CURE = "CURE"
    UNRESOLVABLE_BREACH = "UNRESOLVABLE_BREACH"


class DecisionType(str, Enum):
    """Gate disposition or audit log action classification."""

    APPROVE = "APPROVE"
    REJECT = "REJECT"
    RECORDED = "RECORDED"


class AuditEventType(str, Enum):
    """Event categories captured in the hash-chained audit log."""

    PROPOSAL_DECISION = "PROPOSAL_DECISION"
    CURE_FLAG = "CURE_FLAG"
    CURE_RESOLVED = "CURE_RESOLVED"
    UNRESOLVABLE_BREACH = "UNRESOLVABLE_BREACH"
    MARKET_EVENT = "MARKET_EVENT"


class ShockType(str, Enum):
    """Configurable market stress shock regimes."""

    RATE_SPIKE = "RATE_SPIKE"
    SECTOR_CREDIT_EVENT = "SECTOR_CREDIT_EVENT"
    LIQUIDITY_FREEZE = "LIQUIDITY_FREEZE"


class ReasonCode(str, Enum):
    """Deterministic disposition, compliance, and corporate action codes."""

    APPROVED = "APPROVED"
    APPROVED_CURE = "APPROVED_CURE"
    UNKNOWN_CLIENT = "UNKNOWN_CLIENT"
    UNKNOWN_BOND = "UNKNOWN_BOND"
    INVALID_QUANTITY = "INVALID_QUANTITY"
    BOND_MATURED = "BOND_MATURED"
    BOND_DEFAULTED = "BOND_DEFAULTED"
    INVALID_PRICE = "INVALID_PRICE"
    RESTRICTED_INSTRUMENT = "RESTRICTED_INSTRUMENT"
    INSUFFICIENT_CASH = "INSUFFICIENT_CASH"
    INSUFFICIENT_HOLDINGS = "INSUFFICIENT_HOLDINGS"
    EXCEEDS_INSTRUMENT_LIQUIDITY = "EXCEEDS_INSTRUMENT_LIQUIDITY"
    EXCEEDS_TURNOVER_CAP = "EXCEEDS_TURNOVER_CAP"
    RATING_NOT_ALLOWED = "RATING_NOT_ALLOWED"
    SUB_IG_CAP_EXCEEDED = "SUB_IG_CAP_EXCEEDED"
    LOWEST_BUCKET_CAP_EXCEEDED = "LOWEST_BUCKET_CAP_EXCEEDED"
    MAX_ISSUER_WEIGHT_EXCEEDED = "MAX_ISSUER_WEIGHT_EXCEEDED"
    MAX_SECTOR_WEIGHT_EXCEEDED = "MAX_SECTOR_WEIGHT_EXCEEDED"
    CLIENT_BUY_FROZEN = "CLIENT_BUY_FROZEN"
    NON_REDUCING_TRADE_IN_CURE = "NON_REDUCING_TRADE_IN_CURE"
    INTRODUCES_NEW_BREACH = "INTRODUCES_NEW_BREACH"
    CURE_FLAGGED = "CURE_FLAGGED"
    CURE_RESOLVED = "CURE_RESOLVED"
    UNRESOLVABLE_BREACH_LOGGED = "UNRESOLVABLE_BREACH_LOGGED"
    COUPON_PAID = "COUPON_PAID"
    MATURITY_REDEEMED = "MATURITY_REDEEMED"


@dataclass
class Bond:
    """Corporate bond static terms and daily market valuation state."""

    bond_id: str
    issuer_id: str
    sector: Sector
    rating: Rating
    coupon_bps: int
    coupon_freq: int
    issue_day: int
    maturity_day: int
    par_value_paise: int
    day_count: DayCountConvention
    is_illiquid: bool
    liquidity_cost_bps: int
    daily_volume_limit: int
    clean_price_paise: int | None
    accrued_interest_paise: int
    dirty_price_paise: int | None
    ytm_bps: Decimal | None
    modified_duration: Decimal
    status: BondStatus = BondStatus.ACTIVE
    globally_restricted: bool = False


@dataclass
class Position:
    """Client holding in a single bond instrument."""

    bond_id: str
    quantity: int
    cost_basis_paise: int = 0


@dataclass
class ClientAccount:
    """Mutable internal ledger representation of a client portfolio."""

    client_id: str
    risk_profile: RiskProfile
    max_issuer_weight_bps: int
    max_sector_weight_bps: int
    max_sub_ig_weight_bps: int
    daily_turnover_cap_bps: int
    restricted_bonds: frozenset[str] = field(default_factory=frozenset)
    cash_paise: int = 0
    initial_cash_paise: int = 0
    positions: dict[str, Position] = field(default_factory=dict)
    cumulative_fees_paise: int = 0
    cumulative_coupons_paise: int = 0
    cumulative_redemptions_paise: int = 0
    compliance_state: ComplianceState = ComplianceState.COMPLIANT
    first_breach_day: int | None = None
    cure_deadline_day: int | None = None
    buy_frozen: bool = False
    breach_cause: str | None = None


@dataclass(frozen=True)
class Proposal:
    """Immutable trade proposal produced by an agent or cure engine."""

    proposal_id: str
    agent_name: str
    client_id: str
    bond_id: str
    side: Side
    quantity: int
    rationale: str = ""
    is_cure: bool = False


@dataclass(frozen=True)
class Trade:
    """Immutable executed trade record settled by the ComplianceGate."""

    trade_id: str
    day: int
    proposal_id: str
    agent_name: str
    client_id: str
    bond_id: str
    side: Side
    quantity: int
    execution_price_paise: int
    notional_paise: int
    fee_paise: int


@dataclass(frozen=True)
class ViolationReport:
    """Quantitative summary of active compliance breaches for a client."""

    is_compliant: bool
    total_violation_magnitude: Decimal
    breached_issuers: tuple[str, ...] = ()
    breached_sectors: tuple[Sector, ...] = ()
    disallowed_rating_bonds: tuple[str, ...] = ()
    restricted_bonds_held: tuple[str, ...] = ()
    sub_ig_excess_bps: Decimal = Decimal("0")
    sub_ig_breached: bool = False
    lowest_bucket_excess_bps: Decimal = Decimal("0")
    lowest_bucket_breached: bool = False
    primary_cause: str = ""


@dataclass(frozen=True)
class DecisionRecord:
    """Single deterministic gate disposition for a proposal."""

    proposal_id: str
    day: int
    client_id: str
    bond_id: str
    side: Side
    quantity: int
    decision: DecisionType
    reason_code: ReasonCode
    rule_set_version: str
    execution_price_paise: int | None
    fee_paise: int
    violation_before: Decimal
    violation_after: Decimal
    trade: Trade | None = None
    latency_ns: int = 0


@dataclass(frozen=True)
class AuditEntry:
    """Append-only, SHA-256 hash-chained audit record."""

    seq: int
    day: int
    client_id: str
    rule_set_version: str
    event_type: AuditEventType
    proposal_id: str | None
    agent_name: str | None
    bond_id: str | None
    side: Side | None
    quantity: int | None
    decision: DecisionType
    reason_code: ReasonCode
    execution_price_paise: int | None
    fee_paise: int
    violation_before: Decimal
    violation_after: Decimal
    cause: str | None
    prev_hash: str
    entry_hash: str


@dataclass(frozen=True)
class MarketShock:
    """Scheduled deterministic market stress event."""

    day: int
    shock_type: ShockType
    sector: Sector | None = None
    rate_delta_bps: int = 0
    downgrade_notches: int = 0
    liquidity_multiplier_bps: int = 10_000
    duration_days: int = 1
