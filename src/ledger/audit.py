"""Append-only, SHA-256 hash-chained audit log with tamper detection and state replay."""

from __future__ import annotations

import hashlib
import json
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from decimal import Decimal

from src.domain.models import (
    AuditEntry,
    AuditEventType,
    ClientAccount,
    ComplianceState,
    DecisionType,
    Position,
    ReasonCode,
    Side,
)
from src.domain.money import canonical_decimal


def _clone_client(client: ClientAccount) -> ClientAccount:
    return ClientAccount(
        client_id=client.client_id,
        risk_profile=client.risk_profile,
        max_issuer_weight_bps=client.max_issuer_weight_bps,
        max_sector_weight_bps=client.max_sector_weight_bps,
        max_sub_ig_weight_bps=client.max_sub_ig_weight_bps,
        daily_turnover_cap_bps=client.daily_turnover_cap_bps,
        restricted_bonds=client.restricted_bonds,
        cash_paise=client.cash_paise,
        initial_cash_paise=client.initial_cash_paise,
        positions={
            bid: Position(p.bond_id, p.quantity, p.cost_basis_paise)
            for bid, p in client.positions.items()
        },
        cumulative_fees_paise=client.cumulative_fees_paise,
        cumulative_coupons_paise=client.cumulative_coupons_paise,
        cumulative_redemptions_paise=client.cumulative_redemptions_paise,
        compliance_state=client.compliance_state,
        first_breach_day=client.first_breach_day,
        cure_deadline_day=client.cure_deadline_day,
        buy_frozen=client.buy_frozen,
        breach_cause=client.breach_cause,
    )


@dataclass(frozen=True)
class AuditVerificationResult:
    """Outcome of verifying hash-chain continuity across the entire AuditLog."""

    valid: bool
    checked_entries: int
    error_seq: int | None = None
    reason: str = ""


def _canonical_payload_dict(
    *,
    seq: int,
    day: int,
    client_id: str,
    rule_set_version: str,
    event_type: AuditEventType,
    proposal_id: str | None,
    agent_name: str | None,
    bond_id: str | None,
    side: Side | None,
    quantity: int | None,
    decision: DecisionType,
    reason_code: ReasonCode,
    execution_price_paise: int | None,
    fee_paise: int,
    violation_before: Decimal,
    violation_after: Decimal,
    cause: str | None,
    prev_hash: str,
) -> dict[str, object]:
    """Build canonical dictionary for hashing without wall-clock or float values."""
    return {
        "seq": seq,
        "day": day,
        "client_id": client_id,
        "rule_set_version": rule_set_version,
        "event_type": event_type.value,
        "proposal_id": proposal_id,
        "agent_name": agent_name,
        "bond_id": bond_id,
        "side": side.value if side is not None else None,
        "quantity": quantity,
        "decision": decision.value,
        "reason_code": reason_code.value,
        "execution_price_paise": execution_price_paise,
        "fee_paise": fee_paise,
        "violation_before": canonical_decimal(violation_before),
        "violation_after": canonical_decimal(violation_after),
        "cause": cause,
        "prev_hash": prev_hash,
    }


def _compute_entry_hash(payload: dict[str, object]) -> str:
    """Compute SHA-256 hex digest over deterministic canonical JSON."""
    serialized = json.dumps(
        payload, sort_keys=True, separators=(",", ":"), ensure_ascii=True, allow_nan=False
    )
    return hashlib.sha256(serialized.encode("utf-8")).hexdigest()


class AuditLog:
    """Append-only audit trail hashed with canonical JSON and normalized Decimals."""

    GENESIS_HASH: str = "0" * 64

    def __init__(self) -> None:
        self._entries: list[AuditEntry] = []
        self._head_hash: str = self.GENESIS_HASH

    def append(
        self,
        *,
        day: int,
        client_id: str,
        rule_set_version: str,
        event_type: AuditEventType,
        proposal_id: str | None,
        agent_name: str | None,
        bond_id: str | None,
        side: Side | None,
        quantity: int | None,
        decision: DecisionType,
        reason_code: ReasonCode,
        execution_price_paise: int | None,
        fee_paise: int,
        violation_before: Decimal,
        violation_after: Decimal,
        cause: str | None = None,
    ) -> AuditEntry:
        """Append an immutable hash-chained entry to the audit log."""
        seq = len(self._entries)
        prev_hash = self._head_hash
        payload = _canonical_payload_dict(
            seq=seq,
            day=day,
            client_id=client_id,
            rule_set_version=rule_set_version,
            event_type=event_type,
            proposal_id=proposal_id,
            agent_name=agent_name,
            bond_id=bond_id,
            side=side,
            quantity=quantity,
            decision=decision,
            reason_code=reason_code,
            execution_price_paise=execution_price_paise,
            fee_paise=fee_paise,
            violation_before=violation_before,
            violation_after=violation_after,
            cause=cause,
            prev_hash=prev_hash,
        )
        entry_hash = _compute_entry_hash(payload)
        entry = AuditEntry(
            seq=seq,
            day=day,
            client_id=client_id,
            rule_set_version=rule_set_version,
            event_type=event_type,
            proposal_id=proposal_id,
            agent_name=agent_name,
            bond_id=bond_id,
            side=side,
            quantity=quantity,
            decision=decision,
            reason_code=reason_code,
            execution_price_paise=execution_price_paise,
            fee_paise=fee_paise,
            violation_before=violation_before,
            violation_after=violation_after,
            cause=cause,
            prev_hash=prev_hash,
            entry_hash=entry_hash,
        )
        self._entries.append(entry)
        self._head_hash = entry_hash
        return entry

    @property
    def entries(self) -> tuple[AuditEntry, ...]:
        """Return immutable tuple of all audit entries in append order."""
        return tuple(self._entries)

    def entry_count(self) -> int:
        """Return total number of recorded audit entries in O(1)."""
        return len(self._entries)

    def slice_from(self, start_seq: int) -> Sequence[AuditEntry]:
        """Return entries starting from start_seq without copying the full log."""
        return self._entries[start_seq:]

    @property
    def head_hash(self) -> str:
        """Return the latest entry hash or GENESIS_HASH if empty."""
        return self._head_hash

    def verify(self) -> AuditVerificationResult:
        """Verify sequential indices, prev_hash linkage, and recomputed SHA-256 digests."""
        expected_prev = self.GENESIS_HASH
        for expected_seq, entry in enumerate(self._entries):
            if entry.seq != expected_seq:
                return AuditVerificationResult(
                    valid=False,
                    checked_entries=expected_seq,
                    error_seq=expected_seq,
                    reason=f"Sequence gap or reorder: expected {expected_seq}, got {entry.seq}",
                )
            if entry.prev_hash != expected_prev:
                return AuditVerificationResult(
                    valid=False,
                    checked_entries=expected_seq,
                    error_seq=expected_seq,
                    reason=f"Broken prev_hash link at seq {expected_seq}",
                )
            payload = _canonical_payload_dict(
                seq=entry.seq,
                day=entry.day,
                client_id=entry.client_id,
                rule_set_version=entry.rule_set_version,
                event_type=entry.event_type,
                proposal_id=entry.proposal_id,
                agent_name=entry.agent_name,
                bond_id=entry.bond_id,
                side=entry.side,
                quantity=entry.quantity,
                decision=entry.decision,
                reason_code=entry.reason_code,
                execution_price_paise=entry.execution_price_paise,
                fee_paise=entry.fee_paise,
                violation_before=entry.violation_before,
                violation_after=entry.violation_after,
                cause=entry.cause,
                prev_hash=entry.prev_hash,
            )
            recomputed = _compute_entry_hash(payload)
            if entry.entry_hash != recomputed:
                return AuditVerificationResult(
                    valid=False,
                    checked_entries=expected_seq,
                    error_seq=expected_seq,
                    reason=f"Hash mismatch (tampered payload) at seq {expected_seq}",
                )
            expected_prev = entry.entry_hash

        return AuditVerificationResult(valid=True, checked_entries=len(self._entries))

    def to_canonical_jsonl(self) -> str:
        """Serialize the entire audit log deterministically to canonical JSON Lines."""
        lines: list[str] = []
        for entry in self._entries:
            payload = _canonical_payload_dict(
                seq=entry.seq,
                day=entry.day,
                client_id=entry.client_id,
                rule_set_version=entry.rule_set_version,
                event_type=entry.event_type,
                proposal_id=entry.proposal_id,
                agent_name=entry.agent_name,
                bond_id=entry.bond_id,
                side=entry.side,
                quantity=entry.quantity,
                decision=entry.decision,
                reason_code=entry.reason_code,
                execution_price_paise=entry.execution_price_paise,
                fee_paise=entry.fee_paise,
                violation_before=entry.violation_before,
                violation_after=entry.violation_after,
                cause=entry.cause,
                prev_hash=entry.prev_hash,
            )
            payload["entry_hash"] = entry.entry_hash
            lines.append(
                json.dumps(
                    payload,
                    sort_keys=True,
                    separators=(",", ":"),
                    ensure_ascii=True,
                    allow_nan=False,
                )
            )
        return "\n".join(lines)

    @classmethod
    def from_canonical_jsonl(cls, jsonl_text: str) -> AuditLog:
        """Reconstruct an AuditLog from canonical JSON Lines without recomputing digests."""
        log = cls()
        for raw_line in jsonl_text.splitlines():
            line = raw_line.strip()
            if not line:
                continue
            item = json.loads(line)
            side_raw = item.get("side")
            entry = AuditEntry(
                seq=int(item["seq"]),
                day=int(item["day"]),
                client_id=str(item["client_id"]),
                rule_set_version=str(item["rule_set_version"]),
                event_type=AuditEventType(str(item["event_type"])),
                proposal_id=(
                    str(item["proposal_id"]) if item.get("proposal_id") is not None else None
                ),
                agent_name=(
                    str(item["agent_name"]) if item.get("agent_name") is not None else None
                ),
                bond_id=str(item["bond_id"]) if item.get("bond_id") is not None else None,
                side=Side(str(side_raw)) if side_raw is not None else None,
                quantity=int(item["quantity"]) if item.get("quantity") is not None else None,
                decision=DecisionType(str(item["decision"])),
                reason_code=ReasonCode(str(item["reason_code"])),
                execution_price_paise=(
                    int(item["execution_price_paise"])
                    if item.get("execution_price_paise") is not None
                    else None
                ),
                fee_paise=int(item["fee_paise"]),
                violation_before=Decimal(str(item["violation_before"])),
                violation_after=Decimal(str(item["violation_after"])),
                cause=str(item["cause"]) if item.get("cause") is not None else None,
                prev_hash=str(item["prev_hash"]),
                entry_hash=str(item["entry_hash"]),
            )
            log._entries.append(entry)
            log._head_hash = entry.entry_hash
        return log

    def replay(self, initial_clients: Mapping[str, ClientAccount]) -> dict[str, ClientAccount]:
        """Reconstruct final client cash, positions, fees, and compliance states."""
        state: dict[str, ClientAccount] = {
            cid: _clone_client(acc) for cid, acc in initial_clients.items()
        }
        for entry in self._entries:
            client = state.get(entry.client_id)
            if client is None:
                continue

            if (
                entry.event_type == AuditEventType.PROPOSAL_DECISION
                and entry.decision == DecisionType.APPROVE
            ):
                assert entry.bond_id is not None
                assert entry.side is not None
                assert entry.quantity is not None
                assert entry.execution_price_paise is not None
                notional = entry.quantity * entry.execution_price_paise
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
                    pos = client.positions[entry.bond_id]
                    if entry.quantity == pos.quantity:
                        del client.positions[entry.bond_id]
                    else:
                        reduced_basis = (pos.cost_basis_paise * entry.quantity) // pos.quantity
                        pos.quantity -= entry.quantity
                        pos.cost_basis_paise -= reduced_basis
                client.cumulative_fees_paise += entry.fee_paise

            elif entry.event_type == AuditEventType.MARKET_EVENT:
                assert entry.bond_id is not None
                assert entry.quantity is not None
                assert entry.execution_price_paise is not None
                cash_delta = entry.quantity * entry.execution_price_paise
                client.cash_paise += cash_delta
                if entry.reason_code == ReasonCode.COUPON_PAID:
                    client.cumulative_coupons_paise += cash_delta
                elif entry.reason_code == ReasonCode.MATURITY_REDEEMED:
                    client.cumulative_redemptions_paise += cash_delta
                    client.positions.pop(entry.bond_id, None)

            elif entry.event_type == AuditEventType.CURE_FLAG:
                client.compliance_state = ComplianceState.CURE
                client.first_breach_day = entry.day
                client.buy_frozen = False
                client.breach_cause = entry.cause

            elif entry.event_type == AuditEventType.CURE_RESOLVED:
                client.compliance_state = ComplianceState.COMPLIANT
                client.first_breach_day = None
                client.cure_deadline_day = None
                client.buy_frozen = False
                client.breach_cause = None

            elif entry.event_type == AuditEventType.UNRESOLVABLE_BREACH:
                client.compliance_state = ComplianceState.UNRESOLVABLE_BREACH
                client.buy_frozen = True
                client.breach_cause = entry.cause

        return state
