"""Write-isolated portfolio ledger enforcing structural gate-only mutation (I10)."""

from __future__ import annotations

import hashlib
import json
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from decimal import Decimal

from src.domain.exceptions import UnauthorizedLedgerWriteError
from src.domain.models import (
    AuditEventType,
    Bond,
    ClientAccount,
    ComplianceState,
    DecisionType,
    Position,
    ReasonCode,
    Side,
    Trade,
)
from src.ledger.audit import AuditLog


def hash_client_accounts(clients: Mapping[str, ClientAccount]) -> str:
    """Compute canonical SHA-256 hash over sorted ClientAccount state snapshots."""
    snapshot = {
        cid: {
            "cash_paise": c.cash_paise,
            "cumulative_fees_paise": c.cumulative_fees_paise,
            "cumulative_coupons_paise": c.cumulative_coupons_paise,
            "cumulative_redemptions_paise": c.cumulative_redemptions_paise,
            "compliance_state": c.compliance_state.value,
            "buy_frozen": c.buy_frozen,
            "positions": {bid: c.positions[bid].quantity for bid in sorted(c.positions)},
        }
        for cid, c in sorted(clients.items())
    }
    serialized = json.dumps(
        snapshot, sort_keys=True, separators=(",", ":"), ensure_ascii=True, allow_nan=False
    )
    return hashlib.sha256(serialized.encode("utf-8")).hexdigest()


def clone_client_account(client: ClientAccount) -> ClientAccount:
    """Fast structural defensive clone of a ClientAccount without slow copy.deepcopy."""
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
            bid: Position(pos.bond_id, pos.quantity, pos.cost_basis_paise)
            for bid, pos in client.positions.items()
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


@dataclass
class _ReconcileCursor:
    """Incremental audit-log checkpoint per client for O(1) daily reconciliation."""

    next_seq: int
    expected_cash: int
    expected_fees: int
    expected_coupons: int
    expected_redemptions: int
    expected_units: dict[str, int]


class _GateWriteToken:
    """Unforgeable capability token issued once at Ledger creation solely for ComplianceGate."""


class Ledger:
    """Authoritative portfolio ledger; mutations require the private _GateWriteToken."""

    def __init__(
        self,
        clients: Sequence[ClientAccount],
        audit_log: AuditLog,
        write_token: _GateWriteToken,
    ) -> None:
        self._clients: dict[str, ClientAccount] = {
            c.client_id: clone_client_account(c) for c in clients
        }
        self._reconcile_cursors: dict[str, _ReconcileCursor] = {
            c.client_id: _ReconcileCursor(
                next_seq=0,
                expected_cash=c.cash_paise,
                expected_fees=c.cumulative_fees_paise,
                expected_coupons=c.cumulative_coupons_paise,
                expected_redemptions=c.cumulative_redemptions_paise,
                expected_units={
                    bid: pos.quantity for bid, pos in c.positions.items() if pos.quantity > 0
                },
            )
            for c in clients
        }
        self._audit_log = audit_log
        self._write_token = write_token

    @classmethod
    def create_with_gate_token(
        cls,
        clients: Sequence[ClientAccount],
        audit_log: AuditLog,
    ) -> tuple[Ledger, _GateWriteToken]:
        """Construct a Ledger paired with its unique private _GateWriteToken."""
        token = _GateWriteToken()
        return cls(clients, audit_log, token), token

    def _verify_token(self, token: _GateWriteToken) -> None:
        if token is not self._write_token:
            raise UnauthorizedLedgerWriteError(
                "Unauthorized Ledger mutation attempt: valid ComplianceGate token required."
            )

    @property
    def audit_log(self) -> AuditLog:
        """Expose read access to the backing AuditLog."""
        return self._audit_log

    def apply_approved_trade(self, trade: Trade, token: _GateWriteToken) -> None:
        """Settle an approved trade into cash and positions (gate-only)."""
        self._verify_token(token)
        client = self._clients[trade.client_id]
        if trade.side == Side.BUY:
            client.cash_paise -= trade.notional_paise + trade.fee_paise
            pos = client.positions.get(trade.bond_id)
            if pos is None:
                client.positions[trade.bond_id] = Position(
                    bond_id=trade.bond_id,
                    quantity=trade.quantity,
                    cost_basis_paise=trade.notional_paise,
                )
            else:
                pos.quantity += trade.quantity
                pos.cost_basis_paise += trade.notional_paise
        else:
            client.cash_paise += trade.notional_paise - trade.fee_paise
            pos = client.positions[trade.bond_id]
            if trade.quantity == pos.quantity:
                del client.positions[trade.bond_id]
            else:
                reduced_basis = (pos.cost_basis_paise * trade.quantity) // pos.quantity
                pos.quantity -= trade.quantity
                pos.cost_basis_paise -= reduced_basis
        client.cumulative_fees_paise += trade.fee_paise

    def apply_coupon_or_redemption(
        self,
        *,
        day: int,
        client_id: str,
        bond_id: str,
        cash_delta_paise: int,
        redeem_all_units: bool,
        reason_code: ReasonCode,
        rule_set_version: str,
        token: _GateWriteToken,
    ) -> None:
        """Apply coupon or maturity redemption cash/position update (gate-only)."""
        self._verify_token(token)
        client = self._clients[client_id]
        pos = client.positions.get(bond_id)
        if pos is None or pos.quantity <= 0:
            return
        held_qty = pos.quantity
        total_cash = held_qty * cash_delta_paise
        client.cash_paise += total_cash
        if reason_code == ReasonCode.COUPON_PAID:
            client.cumulative_coupons_paise += total_cash
        elif reason_code == ReasonCode.MATURITY_REDEEMED:
            client.cumulative_redemptions_paise += total_cash
        if redeem_all_units:
            del client.positions[bond_id]

        self._audit_log.append(
            day=day,
            client_id=client_id,
            rule_set_version=rule_set_version,
            event_type=AuditEventType.MARKET_EVENT,
            proposal_id=None,
            agent_name="market_simulator",
            bond_id=bond_id,
            side=None,
            quantity=held_qty,
            decision=DecisionType.RECORDED,
            reason_code=reason_code,
            execution_price_paise=cash_delta_paise,
            fee_paise=0,
            violation_before=Decimal("0"),
            violation_after=Decimal("0"),
            cause=None,
        )

    def set_compliance_state(
        self,
        *,
        day: int,
        client_id: str,
        new_state: ComplianceState,
        first_breach_day: int | None,
        cure_deadline_day: int | None,
        buy_frozen: bool,
        breach_cause: str | None,
        event_type: AuditEventType,
        reason_code: ReasonCode,
        rule_set_version: str,
        violation_magnitude_str: str,
        token: _GateWriteToken,
        decision: DecisionType = DecisionType.RECORDED,
    ) -> None:
        """Persist compliance state transitions via gate capability token."""
        self._verify_token(token)
        client = self._clients[client_id]
        client.compliance_state = new_state
        client.first_breach_day = first_breach_day
        client.cure_deadline_day = cure_deadline_day
        client.buy_frozen = buy_frozen
        client.breach_cause = breach_cause

        v_val = Decimal(violation_magnitude_str)
        self._audit_log.append(
            day=day,
            client_id=client_id,
            rule_set_version=rule_set_version,
            event_type=event_type,
            proposal_id=None,
            agent_name="drift_monitor",
            bond_id=None,
            side=None,
            quantity=None,
            decision=decision,
            reason_code=reason_code,
            execution_price_paise=None,
            fee_paise=0,
            violation_before=v_val,
            violation_after=v_val,
            cause=breach_cause,
        )

    def record_audit_event(
        self,
        *,
        token: _GateWriteToken,
        **kwargs: object,
    ) -> None:
        """Delegate audit entry append through Ledger write gate."""
        self._verify_token(token)
        self._audit_log.append(**kwargs)  # type: ignore[arg-type]

    def client_ids(self) -> tuple[str, ...]:
        """Return ordered tuple of all registered client IDs."""
        return tuple(self._clients.keys())

    def get_client_readonly_copy(self, client_id: str) -> ClientAccount:
        """Return a deep defensive copy of ClientAccount (mutating it does not affect Ledger)."""
        return clone_client_account(self._clients[client_id])

    def get_client_for_gate(self, client_id: str, token: _GateWriteToken) -> ClientAccount:
        """Token-protected read handle for ComplianceGate/Orchestrator hot paths (never mutate)."""
        self._verify_token(token)
        return self._clients[client_id]

    def has_client(self, client_id: str) -> bool:
        """Check whether client_id exists in the ledger."""
        return client_id in self._clients

    def reconcile_client(self, client_id: str, bonds: Mapping[str, Bond]) -> bool:
        """Verify integer conservation (I12) incrementally against AuditLog history."""
        live = self._clients[client_id]
        if live.cash_paise < 0:
            return False
        if any(pos.quantity <= 0 for pos in live.positions.values()):
            return False

        cur = self._reconcile_cursors[client_id]
        total_entries = self._audit_log.entry_count()
        for entry in self._audit_log.slice_from(cur.next_seq):
            if entry.client_id != client_id:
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
                cur.expected_fees += entry.fee_paise
                if entry.side == Side.BUY:
                    cur.expected_cash -= notional + entry.fee_paise
                    cur.expected_units[entry.bond_id] = (
                        cur.expected_units.get(entry.bond_id, 0) + entry.quantity
                    )
                else:
                    cur.expected_cash += notional - entry.fee_paise
                    new_qty = cur.expected_units.get(entry.bond_id, 0) - entry.quantity
                    if new_qty <= 0:
                        cur.expected_units.pop(entry.bond_id, None)
                    else:
                        cur.expected_units[entry.bond_id] = new_qty
            elif entry.event_type == AuditEventType.MARKET_EVENT:
                assert entry.bond_id is not None
                assert entry.quantity is not None
                assert entry.execution_price_paise is not None
                delta = entry.quantity * entry.execution_price_paise
                cur.expected_cash += delta
                if entry.reason_code == ReasonCode.COUPON_PAID:
                    cur.expected_coupons += delta
                elif entry.reason_code == ReasonCode.MATURITY_REDEEMED:
                    cur.expected_redemptions += delta
                    cur.expected_units.pop(entry.bond_id, None)
        cur.next_seq = total_entries

        live_units = {bid: pos.quantity for bid, pos in live.positions.items() if pos.quantity > 0}
        if live.cash_paise != cur.expected_cash:
            return False
        if live.cumulative_fees_paise != cur.expected_fees:
            return False
        if live.cumulative_coupons_paise != cur.expected_coupons:
            return False
        if live.cumulative_redemptions_paise != cur.expected_redemptions:
            return False
        if live_units != cur.expected_units:
            return False

        return all(bid in bonds for bid in live_units)

    def state_hash(self) -> str:
        """Compute canonical SHA-256 hash of all client ledger balances and positions."""
        return hash_client_accounts(self._clients)
