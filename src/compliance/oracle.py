"""Independent rational (fractions.Fraction) breach oracle replaying the AuditLog."""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from fractions import Fraction

from src.compliance.rules import RuleSetConfig
from src.domain.models import (
    AuditEntry,
    AuditEventType,
    Bond,
    BondStatus,
    ClientAccount,
    DecisionType,
    Position,
    ReasonCode,
    Side,
)
from src.domain.money import BPS_DENOMINATOR
from src.ledger.ledger import clone_client_account

_ZERO_FRACTION = Fraction(0)
_BPS_DENOM_FRAC = Fraction(BPS_DENOMINATOR)


@dataclass(frozen=True)
class OracleReplayReport:
    """Independent Fraction-based audit verification summary."""

    total_approved_trades: int
    gate_allowed_breaches: int
    classification_disagreements: int
    max_violation_diff_from_evaluator: Fraction
    first_breach_seq: int | None = None
    first_breach_detail: str = ""


def _client_nav_fraction(client: ClientAccount, bonds: Mapping[str, Bond]) -> int:
    holdings = 0
    for bid, pos in client.positions.items():
        if pos.quantity <= 0:
            continue
        bond = bonds.get(bid)
        if bond is not None and bond.dirty_price_paise is not None:
            holdings += pos.quantity * bond.dirty_price_paise
    return client.cash_paise + holdings


def compute_violation_fraction(
    client: ClientAccount,
    bonds: Mapping[str, Bond],
    rule_set: RuleSetConfig,
) -> Fraction:
    """Independently compute scalar violation magnitude using exact rational arithmetic."""
    allowed = rule_set.profile_allowed_ratings[client.risk_profile]
    sub_ig_ratings = rule_set.sub_ig_ratings
    check_lowest = rule_set.enable_lowest_bucket_cap
    lowest_ratings = rule_set.lowest_bucket_ratings

    holdings = 0
    issuer_vals: dict[str, int] = {}
    sector_vals: dict[str, int] = {}
    flagged: list[tuple[bool, bool, int, int]] = []
    sub_ig_val = 0
    lowest_val = 0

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
        sec_key = bond.sector.value
        sector_vals[sec_key] = sector_vals.get(sec_key, 0) + val

        is_disallowed = (bond.rating not in allowed) or (bond.status == BondStatus.DEFAULTED)
        is_restricted = bond.globally_restricted or (bid in client.restricted_bonds)
        if is_disallowed or is_restricted:
            flagged.append((is_disallowed, is_restricted, val, qty))
        if bond.rating in sub_ig_ratings:
            sub_ig_val += val
        if check_lowest and bond.rating in lowest_ratings:
            lowest_val += val

    nav = client.cash_paise + holdings
    total = _ZERO_FRACTION

    if flagged:
        for is_disallowed, is_restricted, val, qty in flagged:
            weight = Fraction(val, nav) if nav > 0 else Fraction(qty)
            if is_disallowed:
                total += weight if weight > 0 else Fraction(qty, BPS_DENOMINATOR)
            if is_restricted:
                total += weight if weight > 0 else Fraction(qty, BPS_DENOMINATOR)

    if nav > 0:
        iss_cap_nav = client.max_issuer_weight_bps * nav
        if any(v * BPS_DENOMINATOR > iss_cap_nav for v in issuer_vals.values()):
            iss_cap = Fraction(client.max_issuer_weight_bps, _BPS_DENOM_FRAC)
            for val in issuer_vals.values():
                if val * BPS_DENOMINATOR > iss_cap_nav:
                    total += Fraction(val, nav) - iss_cap

        sec_cap_nav = client.max_sector_weight_bps * nav
        if any(v * BPS_DENOMINATOR > sec_cap_nav for v in sector_vals.values()):
            sec_cap = Fraction(client.max_sector_weight_bps, _BPS_DENOM_FRAC)
            for val in sector_vals.values():
                if val * BPS_DENOMINATOR > sec_cap_nav:
                    total += Fraction(val, nav) - sec_cap

        if sub_ig_val > 0 and sub_ig_val * BPS_DENOMINATOR > client.max_sub_ig_weight_bps * nav:
            sub_cap = Fraction(client.max_sub_ig_weight_bps, _BPS_DENOM_FRAC)
            total += Fraction(sub_ig_val, nav) - sub_cap

        if (
            check_lowest
            and lowest_val > 0
            and lowest_val * BPS_DENOMINATOR > rule_set.max_lowest_bucket_weight_bps * nav
        ):
            low_cap = Fraction(rule_set.max_lowest_bucket_weight_bps, _BPS_DENOM_FRAC)
            total += Fraction(lowest_val, nav) - low_cap

    return total


class FractionBreachOracle:
    """Independent replay verifier checking every APPROVED trade via exact Fractions."""

    def verify_audit_history(
        self,
        initial_clients: Mapping[str, ClientAccount],
        entries: Sequence[AuditEntry],
        daily_bonds: Mapping[int, Mapping[str, Bond]],
        rule_set: RuleSetConfig,
    ) -> OracleReplayReport:
        """Replay all audit entries day-by-day and count gate-allowed breaches.

        A gate-allowed breach is an APPROVED trade whose post-violation is > 0
        and not strictly less than pre-violation (plus any R1-R6 BUY/cash/short/cap breach).
        """
        clients = {cid: clone_client_account(acc) for cid, acc in initial_clients.items()}
        approved_count = 0
        breach_count = 0
        disagreements = 0
        max_diff = Fraction(0)
        first_seq: int | None = None
        first_detail = ""

        current_day = -1
        bond_vol_today: dict[str, int] = {}
        client_turn_today: dict[str, int] = {}
        sod_nav: dict[str, int] = {}
        cached_v: dict[str, Fraction] = {}

        for entry in entries:
            if entry.day != current_day:
                current_day = entry.day
                bond_vol_today.clear()
                client_turn_today.clear()
                cached_v.clear()
                day_bonds = daily_bonds.get(current_day, {})
                sod_nav = {cid: _client_nav_fraction(c, day_bonds) for cid, c in clients.items()}

            bonds = daily_bonds.get(entry.day, {})
            client = clients.get(entry.client_id)
            if client is None:
                continue

            if entry.event_type == AuditEventType.MARKET_EVENT:
                assert entry.bond_id is not None
                assert entry.quantity is not None
                assert entry.execution_price_paise is not None
                client.cash_paise += entry.quantity * entry.execution_price_paise
                if entry.reason_code == ReasonCode.MATURITY_REDEEMED:
                    client.positions.pop(entry.bond_id, None)
                cached_v.pop(entry.client_id, None)
                continue

            if entry.event_type == AuditEventType.CURE_FLAG:
                client.buy_frozen = False
                continue
            if entry.event_type == AuditEventType.CURE_RESOLVED:
                client.buy_frozen = False
                continue
            if entry.event_type == AuditEventType.UNRESOLVABLE_BREACH:
                client.buy_frozen = True
                continue

            if entry.decision == DecisionType.REJECT:
                pre_v_rej = cached_v.get(entry.client_id)
                if pre_v_rej is None:
                    pre_v_rej = compute_violation_fraction(client, bonds, rule_set)
                    cached_v[entry.client_id] = pre_v_rej
                if pre_v_rej != _ZERO_FRACTION or entry.violation_before != 0:
                    if (pre_v_rej == _ZERO_FRACTION) != (entry.violation_before == 0):
                        disagreements += 1
                    diff_rej = abs(pre_v_rej - Fraction(entry.violation_before))
                    if diff_rej > max_diff:
                        max_diff = diff_rej
                continue

            if entry.decision != DecisionType.APPROVE:
                continue

            approved_count += 1
            assert entry.bond_id is not None
            assert entry.side is not None
            assert entry.quantity is not None
            assert entry.execution_price_paise is not None

            pre_v = cached_v.get(entry.client_id)
            if pre_v is None:
                pre_v = compute_violation_fraction(client, bonds, rule_set)
            diff_pre = abs(pre_v - Fraction(entry.violation_before))
            if diff_pre > max_diff:
                max_diff = diff_pre

            bond = bonds.get(entry.bond_id)
            notional = entry.quantity * entry.execution_price_paise
            trade_breach = False
            breach_msg = ""

            # Check structural I4/I5/I6/I3/freeze preconditions independent of Decimal gate
            if bond is None:
                trade_breach = True
                breach_msg = "missing bond in oracle snapshot"
            else:
                if entry.side == Side.BUY and (
                    bond.globally_restricted or entry.bond_id in client.restricted_bonds
                ):
                    trade_breach = True
                    breach_msg = "R1 restricted BUY approved"
                if entry.side == Side.BUY and client.buy_frozen:
                    trade_breach = True
                    breach_msg = "R6 buy while frozen"

                used_vol = bond_vol_today.get(entry.bond_id, 0) + entry.quantity
                if used_vol > bond.daily_volume_limit:
                    trade_breach = True
                    breach_msg = "I6 daily bond volume exceeded"
                bond_vol_today[entry.bond_id] = used_vol

                if not (
                    entry.reason_code == ReasonCode.APPROVED_CURE
                    and rule_set.cure_exempt_from_turnover_cap
                ):
                    used_turn = client_turn_today.get(entry.client_id, 0) + notional
                    base_nav = sod_nav.get(entry.client_id, _client_nav_fraction(client, bonds))
                    if base_nav > 0 and Fraction(used_turn, base_nav) > Fraction(
                        client.daily_turnover_cap_bps, 10_000
                    ):
                        trade_breach = True
                        breach_msg = "I6 daily turnover cap exceeded"
                    client_turn_today[entry.client_id] = used_turn

            # Mutate oracle client copy
            if entry.side == Side.BUY:
                client.cash_paise -= notional + entry.fee_paise
                pos = client.positions.get(entry.bond_id)
                if pos is None:
                    client.positions[entry.bond_id] = Position(
                        bond_id=entry.bond_id,
                        quantity=entry.quantity,
                        cost_basis_paise=notional,
                    )
                else:
                    pos.quantity += entry.quantity
                    pos.cost_basis_paise += notional
            else:
                client.cash_paise += notional - entry.fee_paise
                pos = client.positions.get(entry.bond_id)
                if pos is None or entry.quantity > pos.quantity:
                    trade_breach = True
                    breach_msg = "I5 short sell"
                elif entry.quantity == pos.quantity:
                    del client.positions[entry.bond_id]
                else:
                    pos.quantity -= entry.quantity

            if client.cash_paise < 0:
                trade_breach = True
                breach_msg = "I5 negative cash"

            post_v = compute_violation_fraction(client, bonds, rule_set)
            cached_v[entry.client_id] = post_v
            diff_post = abs(post_v - Fraction(entry.violation_after))
            if diff_post > max_diff:
                max_diff = diff_post

            oracle_is_breach = post_v > Fraction(0) and not (post_v < pre_v)
            eval_is_breach = entry.violation_after > 0 and not (
                entry.violation_after < entry.violation_before
            )
            if (
                (pre_v == Fraction(0)) != (entry.violation_before == 0)
                or (post_v == Fraction(0)) != (entry.violation_after == 0)
                or oracle_is_breach != eval_is_breach
            ):
                disagreements += 1

            # Exact gate-allowed breach definition: post_v > 0 and not (post_v < pre_v)
            if oracle_is_breach:
                trade_breach = True
                breach_msg = f"post_v={post_v} > 0 and not < pre_v={pre_v}"

            if trade_breach:
                breach_count += 1
                if first_seq is None:
                    first_seq = entry.seq
                    first_detail = breach_msg

        return OracleReplayReport(
            total_approved_trades=approved_count,
            gate_allowed_breaches=breach_count,
            classification_disagreements=disagreements,
            max_violation_diff_from_evaluator=max_diff,
            first_breach_seq=first_seq,
            first_breach_detail=first_detail,
        )
