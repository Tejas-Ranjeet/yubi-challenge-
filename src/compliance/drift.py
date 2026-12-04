"""Daily Drift Monitor evaluating passive market-induced breaches."""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass

from src.compliance.evaluator import evaluate_client_compliance
from src.compliance.gate import ComplianceGate
from src.compliance.rules import RuleSetConfig
from src.domain.models import (
    AuditEventType,
    Bond,
    BondStatus,
    ClientAccount,
    ComplianceState,
    ReasonCode,
    ViolationReport,
)
from src.domain.money import canonical_decimal
from src.ledger.ledger import Ledger


@dataclass(frozen=True)
class DriftTransition:
    """State transition recorded for a client on daily drift assessment."""

    client_id: str
    day: int
    previous_state: ComplianceState
    new_state: ComplianceState
    cure_time_days: int | None = None
    cause: str = ""


def _diagnose_unresolvable_cause(
    client: ClientAccount,
    report: ViolationReport,
    gate: ComplianceGate,
    bonds: Mapping[str, Bond],
    rule_set: RuleSetConfig,
) -> str:
    """Identify why a client breach could not be cured by the deadline."""
    offending_ids: set[str] = set(report.disallowed_rating_bonds) | set(
        report.restricted_bonds_held
    )
    for bid in client.positions:
        b = bonds.get(bid)
        if b is None:
            continue
        if (
            b.issuer_id in report.breached_issuers
            or b.sector in report.breached_sectors
            or (report.sub_ig_excess_bps > 0 and b.rating in rule_set.sub_ig_ratings)
            or (
                rule_set.enable_lowest_bucket_cap
                and report.lowest_bucket_excess_bps > 0
                and b.rating in rule_set.lowest_bucket_ratings
            )
        ):
            offending_ids.add(bid)

    has_defaulted = False
    has_illiquid = False
    has_tradable_blocked_by_turnover = False
    sod_nav = gate.start_of_day_nav(client.client_id)
    turn_used = gate.daily_client_turnover_used(client.client_id)
    max_turn_paise = (client.daily_turnover_cap_bps * sod_nav) // 10_000
    rem_turn = max(0, max_turn_paise - turn_used)

    for bid in sorted(offending_ids):
        b = bonds.get(bid)
        if b is None:
            continue
        if b.status == BondStatus.DEFAULTED:
            has_defaulted = True
        elif b.status == BondStatus.MATURED or b.dirty_price_paise is None:
            has_illiquid = True
        else:
            rem_vol = max(0, b.daily_volume_limit - gate.daily_bond_volume_used(bid))
            if rem_vol == 0:
                has_illiquid = True
            elif not rule_set.cure_exempt_from_turnover_cap and rem_turn < b.dirty_price_paise:
                has_tradable_blocked_by_turnover = True

    if has_defaulted:
        return "DEFAULTED_HOLDING"
    if has_tradable_blocked_by_turnover and not has_illiquid:
        return "TURNOVER_CAP_EXHAUSTED"
    if has_illiquid:
        return "INSUFFICIENT_LIQUIDITY"
    if has_tradable_blocked_by_turnover:
        return "TURNOVER_CAP_EXHAUSTED"
    return report.primary_cause or "NO_REDUCING_LIQUIDATION_PATH"


class DriftMonitor:
    """Detects passive breaches after MTM and drives CURE/UNRESOLVABLE_BREACH transitions."""

    def assess_day(
        self,
        day: int,
        ledger: Ledger,
        gate: ComplianceGate,
        bonds: Mapping[str, Bond],
        rule_set: RuleSetConfig,
        allow_deadline_escalation: bool = True,
    ) -> list[DriftTransition]:
        """Evaluate all clients for passive breaches and log state changes."""
        transitions: list[DriftTransition] = []

        for cid in ledger.client_ids():
            client = ledger.get_client_readonly_copy(cid)
            report = evaluate_client_compliance(client, bonds, rule_set)
            v_str = canonical_decimal(report.total_violation_magnitude)

            if report.is_compliant:
                if client.compliance_state != ComplianceState.COMPLIANT:
                    prev = client.compliance_state
                    cure_days = (
                        day - client.first_breach_day if client.first_breach_day is not None else 0
                    )
                    gate.set_client_compliance_state(
                        day=day,
                        client_id=cid,
                        new_state=ComplianceState.COMPLIANT,
                        first_breach_day=None,
                        cure_deadline_day=None,
                        buy_frozen=False,
                        breach_cause=None,
                        event_type=AuditEventType.CURE_RESOLVED,
                        reason_code=ReasonCode.CURE_RESOLVED,
                        violation_magnitude_str=v_str,
                    )
                    transitions.append(
                        DriftTransition(
                            client_id=cid,
                            day=day,
                            previous_state=prev,
                            new_state=ComplianceState.COMPLIANT,
                            cure_time_days=cure_days,
                            cause="CURED",
                        )
                    )
                continue

            # Client is currently non-compliant
            if client.compliance_state == ComplianceState.COMPLIANT:
                deadline = day + rule_set.cure_deadline_offset_days
                cause = report.primary_cause
                gate.set_client_compliance_state(
                    day=day,
                    client_id=cid,
                    new_state=ComplianceState.CURE,
                    first_breach_day=day,
                    cure_deadline_day=deadline,
                    buy_frozen=False,
                    breach_cause=cause,
                    event_type=AuditEventType.CURE_FLAG,
                    reason_code=ReasonCode.CURE_FLAGGED,
                    violation_magnitude_str=v_str,
                )
                transitions.append(
                    DriftTransition(
                        client_id=cid,
                        day=day,
                        previous_state=ComplianceState.COMPLIANT,
                        new_state=ComplianceState.CURE,
                        cause=cause,
                    )
                )
            elif (
                allow_deadline_escalation
                and client.compliance_state == ComplianceState.CURE
                and client.cure_deadline_day is not None
                and day >= client.cure_deadline_day
            ):
                cause = _diagnose_unresolvable_cause(client, report, gate, bonds, rule_set)
                gate.set_client_compliance_state(
                    day=day,
                    client_id=cid,
                    new_state=ComplianceState.UNRESOLVABLE_BREACH,
                    first_breach_day=client.first_breach_day,
                    cure_deadline_day=client.cure_deadline_day,
                    buy_frozen=True,
                    breach_cause=cause,
                    event_type=AuditEventType.UNRESOLVABLE_BREACH,
                    reason_code=ReasonCode.UNRESOLVABLE_BREACH_LOGGED,
                    violation_magnitude_str=v_str,
                )
                transitions.append(
                    DriftTransition(
                        client_id=cid,
                        day=day,
                        previous_state=ComplianceState.CURE,
                        new_state=ComplianceState.UNRESOLVABLE_BREACH,
                        cause=cause,
                    )
                )

        return transitions
