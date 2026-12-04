"""Pure compliance evaluator for pre-trade and post-MTM client portfolio states."""

from __future__ import annotations

from collections.abc import Mapping
from decimal import Decimal, localcontext

from src.compliance.rules import RuleSetConfig
from src.domain.models import Bond, BondStatus, ClientAccount, Sector, ViolationReport
from src.domain.money import BPS_DENOMINATOR

_ZERO_DECIMAL = Decimal("0")
_ZERO_QTY_PENALTY = Decimal("0.0001")
_COMPLIANT_REPORT = ViolationReport(
    is_compliant=True,
    total_violation_magnitude=_ZERO_DECIMAL,
)


def compute_nav_paise(client: ClientAccount, bonds: Mapping[str, Bond]) -> int:
    """Compute exact client mark-to-market NAV in integer paise."""
    holdings = 0
    for bid, pos in client.positions.items():
        if pos.quantity <= 0:
            continue
        bond = bonds.get(bid)
        if bond is None or bond.dirty_price_paise is None:
            continue
        holdings += pos.quantity * bond.dirty_price_paise
    return client.cash_paise + holdings


def evaluate_client_compliance(
    client: ClientAccount,
    bonds: Mapping[str, Bond],
    rule_set: RuleSetConfig,
) -> ViolationReport:
    """Evaluate all portfolio invariants against data-driven rule_set.

    Measures scalar violation magnitude across issuer/sector caps, disallowed ratings,
    restricted instruments, and sub-investment-grade limits in high-precision Decimal.
    """
    allowed_ratings = rule_set.profile_allowed_ratings[client.risk_profile]
    sub_ig_ratings = rule_set.sub_ig_ratings
    check_lowest_bucket = rule_set.enable_lowest_bucket_cap
    lowest_bucket_ratings = rule_set.lowest_bucket_ratings

    holdings = 0
    issuer_vals: dict[str, int] = {}
    sector_vals: dict[Sector, int] = {}
    # (bond_id, is_disallowed, is_restricted, val_paise, qty) only for non-compliant holdings
    flagged_bonds: list[tuple[str, bool, bool, int, int]] = []
    sub_ig_paise = 0
    lowest_bucket_paise = 0
    has_defaulted = False

    for bid, pos in client.positions.items():
        qty = pos.quantity
        if qty <= 0:
            continue
        bond = bonds.get(bid)
        if bond is None:
            continue
        price = bond.dirty_price_paise or 0
        val = qty * price
        holdings += val

        issuer_vals[bond.issuer_id] = issuer_vals.get(bond.issuer_id, 0) + val
        sector_vals[bond.sector] = sector_vals.get(bond.sector, 0) + val

        is_defaulted = bond.status == BondStatus.DEFAULTED
        if is_defaulted:
            has_defaulted = True
        is_disallowed = (bond.rating not in allowed_ratings) or is_defaulted
        is_restricted = bond.globally_restricted or (bid in client.restricted_bonds)
        if is_disallowed or is_restricted:
            flagged_bonds.append((bid, is_disallowed, is_restricted, val, qty))
        if bond.rating in sub_ig_ratings:
            sub_ig_paise += val
        if check_lowest_bucket and bond.rating in lowest_bucket_ratings:
            lowest_bucket_paise += val

    nav = client.cash_paise + holdings

    breached_issuers: list[str] = []
    breached_sectors: list[Sector] = []
    sub_ig_breached = False
    lowest_bucket_breached = False
    if nav > 0:
        iss_cap_nav = client.max_issuer_weight_bps * nav
        for iss_id, iss_val in issuer_vals.items():
            if iss_val * BPS_DENOMINATOR > iss_cap_nav:
                breached_issuers.append(iss_id)

        sec_cap_nav = client.max_sector_weight_bps * nav
        for sector, sec_val in sector_vals.items():
            if sec_val * BPS_DENOMINATOR > sec_cap_nav:
                breached_sectors.append(sector)

        if sub_ig_paise > 0 and sub_ig_paise * BPS_DENOMINATOR > client.max_sub_ig_weight_bps * nav:
            sub_ig_breached = True

        if (
            check_lowest_bucket
            and lowest_bucket_paise > 0
            and lowest_bucket_paise * BPS_DENOMINATOR > rule_set.max_lowest_bucket_weight_bps * nav
        ):
            lowest_bucket_breached = True

    if not (
        breached_issuers
        or breached_sectors
        or flagged_bonds
        or sub_ig_breached
        or lowest_bucket_breached
    ):
        return _COMPLIANT_REPORT

    disallowed_bonds: list[str] = []
    restricted_bonds: list[str] = []
    breached_issuers.sort()
    breached_sectors.sort(key=lambda s: s.value)

    with localcontext() as ctx:
        ctx.prec = 28
        violation = _ZERO_DECIMAL
        denom = Decimal(BPS_DENOMINATOR)

        if flagged_bonds:
            flagged_bonds.sort(key=lambda item: item[0])
            dec_nav = Decimal(nav) if nav > 0 else _ZERO_DECIMAL
            for bid, is_disallowed, is_restricted, val, qty in flagged_bonds:
                weight = (Decimal(val) / dec_nav) if nav > 0 else Decimal(qty)
                if is_disallowed:
                    disallowed_bonds.append(bid)
                    violation += weight if weight > 0 else _ZERO_QTY_PENALTY * Decimal(qty)
                if is_restricted:
                    restricted_bonds.append(bid)
                    violation += weight if weight > 0 else _ZERO_QTY_PENALTY * Decimal(qty)

        sub_ig_excess_bps = _ZERO_DECIMAL
        lowest_bucket_excess_bps = _ZERO_DECIMAL
        if nav > 0:
            dec_nav = Decimal(nav)
            if breached_issuers:
                iss_cap_dec = Decimal(client.max_issuer_weight_bps) / denom
                for iss_id in breached_issuers:
                    violation += (Decimal(issuer_vals[iss_id]) / dec_nav) - iss_cap_dec
            if breached_sectors:
                sec_cap_dec = Decimal(client.max_sector_weight_bps) / denom
                for sector in breached_sectors:
                    violation += (Decimal(sector_vals[sector]) / dec_nav) - sec_cap_dec
            if sub_ig_breached:
                sub_ig_excess = (Decimal(sub_ig_paise) / dec_nav) - (
                    Decimal(client.max_sub_ig_weight_bps) / denom
                )
                sub_ig_excess_bps = sub_ig_excess * denom
                violation += sub_ig_excess
            if lowest_bucket_breached:
                lowest_excess = (Decimal(lowest_bucket_paise) / dec_nav) - (
                    Decimal(rule_set.max_lowest_bucket_weight_bps) / denom
                )
                lowest_bucket_excess_bps = lowest_excess * denom
                violation += lowest_excess

    if has_defaulted:
        primary_cause = "DEFAULTED_HOLDING"
    elif disallowed_bonds:
        primary_cause = "DISALLOWED_RATING"
    elif restricted_bonds:
        primary_cause = "RESTRICTED_HOLDING"
    elif breached_issuers:
        primary_cause = "ISSUER_CONCENTRATION"
    elif breached_sectors:
        primary_cause = "SECTOR_CONCENTRATION"
    elif sub_ig_breached:
        primary_cause = "SUB_IG_CAP_EXCEEDED"
    elif lowest_bucket_breached:
        primary_cause = "LOWEST_BUCKET_CAP_EXCEEDED"
    else:
        primary_cause = ""

    return ViolationReport(
        is_compliant=False,
        total_violation_magnitude=violation,
        breached_issuers=tuple(breached_issuers),
        breached_sectors=tuple(breached_sectors),
        disallowed_rating_bonds=tuple(disallowed_bonds),
        restricted_bonds_held=tuple(restricted_bonds),
        sub_ig_excess_bps=sub_ig_excess_bps,
        sub_ig_breached=sub_ig_breached,
        lowest_bucket_excess_bps=lowest_bucket_excess_bps,
        lowest_bucket_breached=lowest_bucket_breached,
        primary_cause=primary_cause,
    )


def compute_violation_magnitude(
    client: ClientAccount,
    bonds: Mapping[str, Bond],
    rule_set: RuleSetConfig,
) -> Decimal:
    """Return total scalar violation magnitude across concentration, rating, and restriction."""
    return evaluate_client_compliance(client, bonds, rule_set).total_violation_magnitude
