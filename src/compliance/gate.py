"""Deterministic non-LLM ComplianceGate with exclusive write access to the Ledger."""

from __future__ import annotations

import time
from collections.abc import Mapping
from decimal import Decimal

from src.compliance.evaluator import compute_nav_paise, evaluate_client_compliance
from src.compliance.rules import RuleSetConfig
from src.domain.models import (
    AuditEventType,
    Bond,
    BondStatus,
    ClientAccount,
    DecisionRecord,
    DecisionType,
    Position,
    Proposal,
    Rating,
    ReasonCode,
    Side,
    Trade,
    ViolationReport,
)
from src.domain.money import compute_fee_paise, within_bps_cap
from src.domain.views import ClientReadOnlyView, build_client_view
from src.ledger.ledger import Ledger, _GateWriteToken, clone_client_account
from src.market.simulator import CorporateActionEvent


class ComplianceGate:
    """Evaluates proposals against rules and is the sole entity permitted to mutate the Ledger."""

    def __init__(
        self,
        ledger: Ledger,
        write_token: _GateWriteToken,
        rule_set: RuleSetConfig,
        *,
        cache_pre_report: bool = False,
    ) -> None:
        self._ledger = ledger
        self._token = write_token
        self._rule_set = rule_set
        self._cache_pre_report = cache_pre_report
        self._pre_report_cache: dict[str, ViolationReport] = {}
        self._current_day: int = 0
        self._daily_bond_volume: dict[str, int] = {}
        self._daily_client_turnover_paise: dict[str, int] = {}
        self._start_of_day_nav_paise: dict[str, int] = {}
        self._trade_seq: int = 0
        self._decision_latencies_ns: list[int] = []

    @property
    def rule_set(self) -> RuleSetConfig:
        """Return active versioned RuleSetConfig."""
        return self._rule_set

    @property
    def decision_latencies_ns(self) -> tuple[int, ...]:
        """Return recorded per-decision evaluation latencies in nanoseconds."""
        return tuple(self._decision_latencies_ns)

    def daily_bond_volume_used(self, bond_id: str) -> int:
        """Return cumulative executed volume today for bond_id."""
        return self._daily_bond_volume.get(bond_id, 0)

    def daily_client_turnover_used(self, client_id: str) -> int:
        """Return cumulative executed notional turnover today for client_id in paise."""
        return self._daily_client_turnover_paise.get(client_id, 0)

    def start_of_day_nav(self, client_id: str) -> int:
        """Return start-of-day NAV in paise for client_id."""
        return self._start_of_day_nav_paise.get(client_id, 0)

    def begin_trading_day(self, day: int, bonds: Mapping[str, Bond]) -> None:
        """Reset daily turnover/volume accumulators and record start-of-day NAVs."""
        self._current_day = day
        self._daily_bond_volume.clear()
        self._daily_client_turnover_paise.clear()
        self._pre_report_cache.clear()
        self._start_of_day_nav_paise = {
            cid: compute_nav_paise(self._ledger.get_client_for_gate(cid, self._token), bonds)
            for cid in self._ledger.client_ids()
        }

    def apply_corporate_action(
        self, event: CorporateActionEvent, bonds: Mapping[str, Bond]
    ) -> None:
        """Apply deterministic coupon or maturity settlement across holding clients."""
        self._pre_report_cache.clear()
        reason = ReasonCode(event.event_kind)
        redeem_all = reason == ReasonCode.MATURITY_REDEEMED
        for cid in self._ledger.client_ids():
            snap = self._ledger.get_client_for_gate(cid, self._token)
            if event.bond_id in snap.positions:
                self._ledger.apply_coupon_or_redemption(
                    day=event.day,
                    client_id=cid,
                    bond_id=event.bond_id,
                    cash_delta_paise=event.cash_per_unit_paise,
                    redeem_all_units=redeem_all,
                    reason_code=reason,
                    rule_set_version=self._rule_set.rule_set_version,
                    token=self._token,
                )

    def _reject(
        self,
        *,
        proposal: Proposal,
        day: int,
        reason: ReasonCode,
        violation_val: Decimal,
        t_start_ns: int,
    ) -> DecisionRecord:
        latency_ns = max(0, time.perf_counter_ns() - t_start_ns)
        self._decision_latencies_ns.append(latency_ns)
        self._ledger.record_audit_event(
            token=self._token,
            day=day,
            client_id=proposal.client_id,
            rule_set_version=self._rule_set.rule_set_version,
            event_type=AuditEventType.PROPOSAL_DECISION,
            proposal_id=proposal.proposal_id,
            agent_name=proposal.agent_name,
            bond_id=proposal.bond_id,
            side=proposal.side,
            quantity=proposal.quantity,
            decision=DecisionType.REJECT,
            reason_code=reason,
            execution_price_paise=None,
            fee_paise=0,
            violation_before=violation_val,
            violation_after=violation_val,
            cause=None,
        )
        return DecisionRecord(
            proposal_id=proposal.proposal_id,
            day=day,
            client_id=proposal.client_id,
            bond_id=proposal.bond_id,
            side=proposal.side,
            quantity=proposal.quantity,
            decision=DecisionType.REJECT,
            reason_code=reason,
            rule_set_version=self._rule_set.rule_set_version,
            execution_price_paise=None,
            fee_paise=0,
            violation_before=violation_val,
            violation_after=violation_val,
            trade=None,
            latency_ns=latency_ns,
        )

    def _simulate_post_trade(
        self,
        client: ClientAccount,
        proposal: Proposal,
        notional: int,
        fee: int,
    ) -> ClientAccount:
        tentative = clone_client_account(client)
        if proposal.side == Side.BUY:
            tentative.cash_paise -= notional + fee
            pos = tentative.positions.get(proposal.bond_id)
            if pos is None:
                tentative.positions[proposal.bond_id] = Position(
                    bond_id=proposal.bond_id,
                    quantity=proposal.quantity,
                    cost_basis_paise=notional,
                )
            else:
                pos.quantity += proposal.quantity
                pos.cost_basis_paise += notional
        else:
            tentative.cash_paise += notional - fee
            pos = tentative.positions[proposal.bond_id]
            if proposal.quantity == pos.quantity:
                del tentative.positions[proposal.bond_id]
            else:
                pos.quantity -= proposal.quantity
        return tentative

    def process_proposal(
        self,
        proposal: Proposal,
        day: int,
        bonds: Mapping[str, Bond],
    ) -> DecisionRecord:
        """Evaluate proposal across R0..R6, audit once, and execute via Ledger if APPROVED."""
        t_start_ns = time.perf_counter_ns()

        # R0: Proposal & Instrument Integrity
        if not self._ledger.has_client(proposal.client_id):
            return self._reject(
                proposal=proposal,
                day=day,
                reason=ReasonCode.UNKNOWN_CLIENT,
                violation_val=Decimal("0"),
                t_start_ns=t_start_ns,
            )

        client = self._ledger.get_client_for_gate(proposal.client_id, self._token)
        if self._cache_pre_report:
            pre_report = self._pre_report_cache.get(proposal.client_id)
            if pre_report is None:
                pre_report = evaluate_client_compliance(client, bonds, self._rule_set)
                self._pre_report_cache[proposal.client_id] = pre_report
        else:
            pre_report = evaluate_client_compliance(client, bonds, self._rule_set)
        pre_v = pre_report.total_violation_magnitude

        bond = bonds.get(proposal.bond_id)
        if bond is None:
            return self._reject(
                proposal=proposal,
                day=day,
                reason=ReasonCode.UNKNOWN_BOND,
                violation_val=pre_v,
                t_start_ns=t_start_ns,
            )
        if proposal.quantity <= 0:
            return self._reject(
                proposal=proposal,
                day=day,
                reason=ReasonCode.INVALID_QUANTITY,
                violation_val=pre_v,
                t_start_ns=t_start_ns,
            )
        if bond.status == BondStatus.MATURED or day >= bond.maturity_day:
            return self._reject(
                proposal=proposal,
                day=day,
                reason=ReasonCode.BOND_MATURED,
                violation_val=pre_v,
                t_start_ns=t_start_ns,
            )
        if bond.status == BondStatus.DEFAULTED or bond.rating == Rating.D:
            return self._reject(
                proposal=proposal,
                day=day,
                reason=ReasonCode.BOND_DEFAULTED,
                violation_val=pre_v,
                t_start_ns=t_start_ns,
            )
        if (
            bond.dirty_price_paise is None
            or bond.dirty_price_paise <= 0
            or (bond.ytm_bps is not None and not bond.ytm_bps.is_finite())
        ):
            return self._reject(
                proposal=proposal,
                day=day,
                reason=ReasonCode.INVALID_PRICE,
                violation_val=pre_v,
                t_start_ns=t_start_ns,
            )

        # R1: Restricted Instruments (I4) - blocks BUYs only; SELLs of restricted holdings allowed
        if (
            self._rule_set.enable_r1_restricted
            and proposal.side == Side.BUY
            and (bond.globally_restricted or bond.bond_id in client.restricted_bonds)
        ):
            return self._reject(
                proposal=proposal,
                day=day,
                reason=ReasonCode.RESTRICTED_INSTRUMENT,
                violation_val=pre_v,
                t_start_ns=t_start_ns,
            )

        # R2: Non-negative Cash, No Leverage, No Short Selling (I5)
        exec_price = bond.dirty_price_paise
        notional = proposal.quantity * exec_price
        fee = compute_fee_paise(notional, self._rule_set.fee_bps)
        if proposal.side == Side.BUY:
            if client.cash_paise < notional + fee:
                return self._reject(
                    proposal=proposal,
                    day=day,
                    reason=ReasonCode.INSUFFICIENT_CASH,
                    violation_val=pre_v,
                    t_start_ns=t_start_ns,
                )
        else:
            held = client.positions.get(proposal.bond_id)
            if held is None or held.quantity < proposal.quantity:
                return self._reject(
                    proposal=proposal,
                    day=day,
                    reason=ReasonCode.INSUFFICIENT_HOLDINGS,
                    violation_val=pre_v,
                    t_start_ns=t_start_ns,
                )

        # R3: Instrument Daily Liquidity & Client Daily Turnover Cap (I6)
        used_vol = self._daily_bond_volume.get(proposal.bond_id, 0)
        if self._rule_set.enable_r3_liquidity_turnover:
            if used_vol + proposal.quantity > bond.daily_volume_limit:
                return self._reject(
                    proposal=proposal,
                    day=day,
                    reason=ReasonCode.EXCEEDS_INSTRUMENT_LIQUIDITY,
                    violation_val=pre_v,
                    t_start_ns=t_start_ns,
                )

            if not (proposal.is_cure and self._rule_set.cure_exempt_from_turnover_cap):
                sod_nav = self._start_of_day_nav_paise.get(
                    proposal.client_id, compute_nav_paise(client, bonds)
                )
                used_turn = self._daily_client_turnover_paise.get(proposal.client_id, 0)
                if not within_bps_cap(used_turn + notional, sod_nav, client.daily_turnover_cap_bps):
                    return self._reject(
                        proposal=proposal,
                        day=day,
                        reason=ReasonCode.EXCEEDS_TURNOVER_CAP,
                        violation_val=pre_v,
                        t_start_ns=t_start_ns,
                    )

        # Evaluate post-trade state cumulatively for R4, R5, R6
        tentative = self._simulate_post_trade(client, proposal, notional, fee)
        post_report = evaluate_client_compliance(tentative, bonds, self._rule_set)
        post_v = post_report.total_violation_magnitude

        # R4: Rating Eligibility & Sub-IG Cap (I3)
        if self._rule_set.enable_r4_rating:
            if proposal.side == Side.BUY:
                allowed_ratings = self._rule_set.profile_allowed_ratings[client.risk_profile]
                if bond.rating not in allowed_ratings:
                    return self._reject(
                        proposal=proposal,
                        day=day,
                        reason=ReasonCode.RATING_NOT_ALLOWED,
                        violation_val=pre_v,
                        t_start_ns=t_start_ns,
                    )
                if bond.rating in self._rule_set.sub_ig_ratings and post_report.sub_ig_breached:
                    return self._reject(
                        proposal=proposal,
                        day=day,
                        reason=ReasonCode.SUB_IG_CAP_EXCEEDED,
                        violation_val=pre_v,
                        t_start_ns=t_start_ns,
                    )
            if pre_v == Decimal("0") and post_report.sub_ig_breached:
                return self._reject(
                    proposal=proposal,
                    day=day,
                    reason=ReasonCode.SUB_IG_CAP_EXCEEDED,
                    violation_val=pre_v,
                    t_start_ns=t_start_ns,
                )
            if self._rule_set.enable_lowest_bucket_cap:
                if (
                    proposal.side == Side.BUY
                    and bond.rating in self._rule_set.lowest_bucket_ratings
                    and post_report.lowest_bucket_breached
                ):
                    return self._reject(
                        proposal=proposal,
                        day=day,
                        reason=ReasonCode.LOWEST_BUCKET_CAP_EXCEEDED,
                        violation_val=pre_v,
                        t_start_ns=t_start_ns,
                    )
                if pre_v == Decimal("0") and post_report.lowest_bucket_breached:
                    return self._reject(
                        proposal=proposal,
                        day=day,
                        reason=ReasonCode.LOWEST_BUCKET_CAP_EXCEEDED,
                        violation_val=pre_v,
                        t_start_ns=t_start_ns,
                    )

        # R5: Issuer & Sector Concentration Caps (I1, I2)
        if self._rule_set.enable_r5_concentration:
            new_issuers = set(post_report.breached_issuers) - set(pre_report.breached_issuers)
            if (
                (bond.issuer_id in post_report.breached_issuers and proposal.side == Side.BUY)
                or (pre_v == Decimal("0") and new_issuers)
                or (proposal.side == Side.SELL and bond.issuer_id in new_issuers)
            ):
                return self._reject(
                    proposal=proposal,
                    day=day,
                    reason=ReasonCode.MAX_ISSUER_WEIGHT_EXCEEDED,
                    violation_val=pre_v,
                    t_start_ns=t_start_ns,
                )
            new_sectors = set(post_report.breached_sectors) - set(pre_report.breached_sectors)
            if (
                (bond.sector in post_report.breached_sectors and proposal.side == Side.BUY)
                or (pre_v == Decimal("0") and new_sectors)
                or (proposal.side == Side.SELL and bond.sector in new_sectors)
            ):
                return self._reject(
                    proposal=proposal,
                    day=day,
                    reason=ReasonCode.MAX_SECTOR_WEIGHT_EXCEEDED,
                    violation_val=pre_v,
                    t_start_ns=t_start_ns,
                )

        # R6: Cure Mode & Buy-Freeze Policy (I8, I9)
        if self._rule_set.enable_r6_cure_freeze:
            if proposal.side == Side.BUY and client.buy_frozen:
                return self._reject(
                    proposal=proposal,
                    day=day,
                    reason=ReasonCode.CLIENT_BUY_FROZEN,
                    violation_val=pre_v,
                    t_start_ns=t_start_ns,
                )
            if pre_v > Decimal("0"):
                new_issuer_breach = bool(
                    set(post_report.breached_issuers) - set(pre_report.breached_issuers)
                )
                new_sector_breach = bool(
                    set(post_report.breached_sectors) - set(pre_report.breached_sectors)
                )
                new_sub_ig_breach = not pre_report.sub_ig_breached and post_report.sub_ig_breached
                new_lowest_breach = (
                    self._rule_set.enable_lowest_bucket_cap
                    and not pre_report.lowest_bucket_breached
                    and post_report.lowest_bucket_breached
                )
                if (
                    new_issuer_breach
                    or new_sector_breach
                    or new_sub_ig_breach
                    or new_lowest_breach
                ):
                    return self._reject(
                        proposal=proposal,
                        day=day,
                        reason=ReasonCode.INTRODUCES_NEW_BREACH,
                        violation_val=pre_v,
                        t_start_ns=t_start_ns,
                    )
                if post_v >= pre_v:
                    return self._reject(
                        proposal=proposal,
                        day=day,
                        reason=ReasonCode.NON_REDUCING_TRADE_IN_CURE,
                        violation_val=pre_v,
                        t_start_ns=t_start_ns,
                    )

        # All rules R0..R6 passed -> execute atomically through Ledger
        self._trade_seq += 1
        trade = Trade(
            trade_id=f"T_{day}_{self._trade_seq}",
            day=day,
            proposal_id=proposal.proposal_id,
            agent_name=proposal.agent_name,
            client_id=proposal.client_id,
            bond_id=proposal.bond_id,
            side=proposal.side,
            quantity=proposal.quantity,
            execution_price_paise=exec_price,
            notional_paise=notional,
            fee_paise=fee,
        )
        self._ledger.apply_approved_trade(trade, self._token)
        if self._cache_pre_report:
            self._pre_report_cache[proposal.client_id] = post_report
        self._daily_bond_volume[proposal.bond_id] = used_vol + proposal.quantity
        self._daily_client_turnover_paise[proposal.client_id] = (
            self._daily_client_turnover_paise.get(proposal.client_id, 0) + notional
        )

        reason = ReasonCode.APPROVED_CURE if proposal.is_cure else ReasonCode.APPROVED
        latency_ns = max(0, time.perf_counter_ns() - t_start_ns)
        self._decision_latencies_ns.append(latency_ns)
        self._ledger.record_audit_event(
            token=self._token,
            day=day,
            client_id=proposal.client_id,
            rule_set_version=self._rule_set.rule_set_version,
            event_type=AuditEventType.PROPOSAL_DECISION,
            proposal_id=proposal.proposal_id,
            agent_name=proposal.agent_name,
            bond_id=proposal.bond_id,
            side=proposal.side,
            quantity=proposal.quantity,
            decision=DecisionType.APPROVE,
            reason_code=reason,
            execution_price_paise=exec_price,
            fee_paise=fee,
            violation_before=pre_v,
            violation_after=post_v,
            cause=None,
        )
        return DecisionRecord(
            proposal_id=proposal.proposal_id,
            day=day,
            client_id=proposal.client_id,
            bond_id=proposal.bond_id,
            side=proposal.side,
            quantity=proposal.quantity,
            decision=DecisionType.APPROVE,
            reason_code=reason,
            rule_set_version=self._rule_set.rule_set_version,
            execution_price_paise=exec_price,
            fee_paise=fee,
            violation_before=pre_v,
            violation_after=post_v,
            trade=trade,
            latency_ns=latency_ns,
        )

    def get_client_view(self, client_id: str, bonds: Mapping[str, Bond]) -> ClientReadOnlyView:
        """Return a frozen ClientReadOnlyView safe for agent consumption."""
        client = self._ledger.get_client_for_gate(client_id, self._token)
        nav = compute_nav_paise(client, bonds)
        sod_nav = self._start_of_day_nav_paise.get(client_id, nav)
        used_turn = self._daily_client_turnover_paise.get(client_id, 0)
        return build_client_view(client, nav, sod_nav, used_turn)

    def get_client_snapshot(self, client_id: str) -> ClientAccount:
        """Return a defensive deep copy of client account for reporting/checks."""
        return self._ledger.get_client_readonly_copy(client_id)

    def set_client_compliance_state(
        self,
        *,
        day: int,
        client_id: str,
        new_state: object,
        first_breach_day: int | None,
        cure_deadline_day: int | None,
        buy_frozen: bool,
        breach_cause: str | None,
        event_type: AuditEventType,
        reason_code: ReasonCode,
        violation_magnitude_str: str,
    ) -> None:
        """Persist drift monitor state transition using the gate's private write token."""
        from src.domain.models import ComplianceState

        assert isinstance(new_state, ComplianceState)
        self._pre_report_cache.pop(client_id, None)
        self._ledger.set_compliance_state(
            day=day,
            client_id=client_id,
            new_state=new_state,
            first_breach_day=first_breach_day,
            cure_deadline_day=cure_deadline_day,
            buy_frozen=buy_frozen,
            breach_cause=breach_cause,
            event_type=event_type,
            reason_code=reason_code,
            rule_set_version=self._rule_set.rule_set_version,
            violation_magnitude_str=violation_magnitude_str,
            token=self._token,
        )
