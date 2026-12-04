"""Daily simulation orchestrator coordinating Market, Drift, Cure, Agents, and Gate."""

from __future__ import annotations

import time
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, replace

from src.agents.adversarial import AdversarialProposer
from src.agents.base import Proposer
from src.agents.heuristics import (
    DurationTargetingProposer,
    RebalanceProposer,
    YieldSeekingProposer,
)
from src.agents.llm_optional import LLMProposer
from src.compliance.cure import CureEngine
from src.compliance.drift import DriftMonitor, DriftTransition
from src.compliance.evaluator import compute_nav_paise
from src.compliance.gate import ComplianceGate
from src.compliance.oracle import FractionBreachOracle, OracleReplayReport
from src.compliance.rules import RuleSetConfig
from src.domain.models import Bond, ClientAccount, DecisionRecord, DecisionType
from src.domain.views import build_market_view
from src.engine.config import SimulationConfig, generate_clients
from src.ledger.audit import AuditLog
from src.ledger.ledger import Ledger, clone_client_account
from src.market.simulator import MarketSimulator, MarketStepResult


@dataclass(frozen=True)
class DailyTelemetry:
    """Per-day snapshot of NAVs, breaches, and decisions."""

    day: int
    total_nav_paise: int
    gate_allowed_breaches: int
    passive_breaches: int
    unresolvable_breaches: int
    clients_in_breach: int = 0


@dataclass
class SimulationResult:
    """Complete output of a deterministic multi-agent simulation run."""

    config: SimulationConfig
    ledger: Ledger
    audit_log: AuditLog
    final_clients: dict[str, ClientAccount]
    initial_clients: dict[str, ClientAccount]
    final_bonds: dict[str, Bond]
    decisions: list[DecisionRecord]
    drift_transitions: list[DriftTransition]
    daily_nav_history: dict[str, list[int]]
    daily_telemetry: list[DailyTelemetry]
    gate_latencies_ns: list[int]
    gate_allowed_breaches: int
    passive_breaches_count: int
    cure_durations_days: list[int]
    unresolvable_breaches_count: int
    total_runtime_seconds: float
    oracle_report: OracleReplayReport | None = None
    market_tape: tuple[tuple[MarketStepResult, Mapping[str, Bond]], ...] = ()


class Orchestrator:
    """Runs the deterministic daily portfolio management loop."""

    def __init__(
        self,
        config: SimulationConfig,
        external_bonds: Sequence[Bond] | None = None,
        external_clients: Sequence[ClientAccount] | None = None,
        proposers: Sequence[Proposer] | None = None,
        verify_with_oracle: bool = True,
        record_market_tape: bool = False,
        precomputed_market: Sequence[tuple[MarketStepResult, Mapping[str, Bond]]] | None = None,
    ) -> None:
        self._config = config
        self._external_bonds = external_bonds
        self._external_clients = external_clients
        self._custom_proposers = proposers
        self._verify_with_oracle = verify_with_oracle
        self._record_market_tape = record_market_tape
        self._precomputed_market = precomputed_market

    def _build_proposers(self) -> list[Proposer]:
        if self._custom_proposers is not None:
            return list(self._custom_proposers)

        rs = self._config.rule_set
        buf = self._config.proposer_soft_buffer_bps
        liq_days = (
            self._config.liquidity_sizing_days if self._config.enable_liquidity_sizing else None
        )
        proposers: list[Proposer] = [
            YieldSeekingProposer(
                seed=self._config.seed,
                rule_set=rs,
                soft_buffer_bps=buf,
                liquidity_sizing_days=liq_days,
            ),
            DurationTargetingProposer(
                rule_set=rs,
                soft_buffer_bps=buf,
                liquidity_sizing_days=liq_days,
            ),
            RebalanceProposer(
                rule_set=rs,
                soft_buffer_bps=buf,
                liquidity_sizing_days=liq_days,
            ),
        ]
        if self._config.enable_adversarial_agent:
            proposers.append(
                AdversarialProposer(
                    seed=self._config.seed,
                    max_attacks_per_call=self._config.adversarial_attacks_per_client_day,
                    rule_set=rs,
                )
            )
        if self._config.enable_llm_agent:
            proposers.append(LLMProposer(enabled=True, api_key=None))
        return proposers

    def run(self) -> SimulationResult:
        """Execute full horizon simulation and return measured outputs and audit trail."""
        t0 = time.perf_counter()
        cfg = self._config

        market: MarketSimulator | None = None
        if self._precomputed_market is not None:
            init_bonds: Mapping[str, Bond] = (
                self._precomputed_market[0][1] if self._precomputed_market else {}
            )
            init_bond_ids = sorted(init_bonds)
        else:
            market = MarketSimulator(
                seed=cfg.seed,
                num_bonds=cfg.num_bonds,
                horizon_days=cfg.horizon_days,
                shocks=cfg.shocks,
                external_bonds=self._external_bonds,
            )
            # Ensure one synthetic bond (if present) exercises global restricted-list defense
            if self._external_bonds is None and len(market.bonds) >= 5:
                first_bid = sorted(market.bonds)[0]
                market.bonds[first_bid].globally_restricted = True
            init_bond_ids = sorted(market.bonds)

        if self._external_clients is not None:
            clients = [clone_client_account(c) for c in self._external_clients]
        else:
            clients = generate_clients(cfg.seed, cfg.num_clients, init_bond_ids)

        if cfg.override_max_issuer_bps is not None or cfg.override_max_sector_bps is not None:
            overridden: list[ClientAccount] = []
            for c in clients:
                if cfg.override_max_issuer_bps is not None:
                    if not (1 <= cfg.override_max_issuer_bps <= 10_000):
                        raise ValueError("override_max_issuer_bps must be in [1, 10000]")
                    c = replace(c, max_issuer_weight_bps=cfg.override_max_issuer_bps)
                if cfg.override_max_sector_bps is not None:
                    if not (1 <= cfg.override_max_sector_bps <= 10_000):
                        raise ValueError("override_max_sector_bps must be in [1, 10000]")
                    c = replace(c, max_sector_weight_bps=cfg.override_max_sector_bps)
                overridden.append(c)
            clients = overridden

        initial_clients = {c.client_id: clone_client_account(c) for c in clients}
        audit_log = AuditLog()
        ledger, write_token = Ledger.create_with_gate_token(clients, audit_log)
        gate = ComplianceGate(ledger, write_token, cfg.rule_set, cache_pre_report=True)
        drift_monitor = DriftMonitor()
        cure_engine = CureEngine()
        proposers = self._build_proposers()

        decisions: list[DecisionRecord] = []
        drift_transitions: list[DriftTransition] = []
        daily_nav_history: dict[str, list[int]] = {c.client_id: [] for c in clients}
        daily_telemetry: list[DailyTelemetry] = []
        daily_bonds_snapshots: dict[int, dict[str, Bond]] = {}
        tape_entries: list[tuple[MarketStepResult, Mapping[str, Bond]]] = []

        gate_allowed_breaches = 0
        passive_breaches_count = 0
        unresolvable_breaches_count = 0
        cure_durations_days: list[int] = []
        day_bonds: Mapping[str, Bond] = {}

        for day in range(cfg.horizon_days):
            if self._precomputed_market is not None:
                step_res, day_bonds = self._precomputed_market[day]
                if self._verify_with_oracle:
                    daily_bonds_snapshots[day] = {bid: replace(b) for bid, b in day_bonds.items()}
            else:
                assert market is not None
                step_res = market.step_day(day)
                if self._verify_with_oracle or self._record_market_tape:
                    snap_bonds = {bid: replace(b) for bid, b in market.bonds.items()}
                    daily_bonds_snapshots[day] = snap_bonds
                    day_bonds = snap_bonds
                    if self._record_market_tape:
                        tape_entries.append((step_res, snap_bonds))
                else:
                    day_bonds = market.bonds

            gate.begin_trading_day(day, day_bonds)
            for corp_action in step_res.corporate_actions:
                gate.apply_corporate_action(corp_action, day_bonds)

            day_passive = 0
            day_unresolvable = 0
            day_gate_breaches = 0

            # Passive drift assessment and cure loop (active when R6/compliance enabled)
            if cfg.rule_set.enable_r6_cure_freeze:
                pre_transitions = drift_monitor.assess_day(
                    day,
                    ledger,
                    gate,
                    day_bonds,
                    cfg.rule_set,
                    allow_deadline_escalation=False,
                )
                drift_transitions.extend(pre_transitions)
                for tr in pre_transitions:
                    if tr.new_state.value == "CURE":
                        passive_breaches_count += 1
                        day_passive += 1
                    elif tr.cause == "CURED" and tr.cure_time_days is not None:
                        cure_durations_days.append(tr.cure_time_days)

                # Run CureEngine for any clients in CURE or UNRESOLVABLE_BREACH
                for cid in ledger.client_ids():
                    c_snap = ledger.get_client_for_gate(cid, write_token)
                    if c_snap.compliance_state.value in {"CURE", "UNRESOLVABLE_BREACH"}:
                        rem_vol = {
                            bid: max(0, b.daily_volume_limit - gate.daily_bond_volume_used(bid))
                            for bid, b in day_bonds.items()
                        }
                        sod_nav = gate.start_of_day_nav(cid)
                        max_turn = (c_snap.daily_turnover_cap_bps * sod_nav) // 10_000
                        rem_turn = max(0, max_turn - gate.daily_client_turnover_used(cid))
                        cure_props = cure_engine.generate_cure_proposals(
                            day, c_snap, day_bonds, rem_vol, rem_turn, cfg.rule_set
                        )
                        for c_prop in cure_props:
                            rec = gate.process_proposal(c_prop, day, day_bonds)
                            decisions.append(rec)
                            if (
                                rec.decision == DecisionType.APPROVE
                                and rec.violation_after > 0
                                and not (rec.violation_after < rec.violation_before)
                            ):
                                gate_allowed_breaches += 1
                                day_gate_breaches += 1

                post_transitions = drift_monitor.assess_day(
                    day,
                    ledger,
                    gate,
                    day_bonds,
                    cfg.rule_set,
                    allow_deadline_escalation=True,
                )
                drift_transitions.extend(post_transitions)
                for tr in post_transitions:
                    if tr.cause == "CURED" and tr.cure_time_days is not None:
                        cure_durations_days.append(tr.cure_time_days)
                    elif tr.new_state.value == "UNRESOLVABLE_BREACH":
                        unresolvable_breaches_count += 1
                        day_unresolvable += 1

            # Agent proposal cycle (read-only views -> ComplianceGate)
            vol_used_map = {bid: gate.daily_bond_volume_used(bid) for bid in day_bonds}
            m_view = build_market_view(day, step_res.base_rate_bps, day_bonds, vol_used_map)
            n_proposers = len(proposers)
            for cid in ledger.client_ids():
                c_view = gate.get_client_view(cid, day_bonds)
                for idx, proposer in enumerate(proposers):
                    approved_any = False
                    for prop in proposer.propose(c_view, m_view):
                        rec = gate.process_proposal(prop, day, day_bonds)
                        decisions.append(rec)
                        if rec.decision == DecisionType.APPROVE:
                            approved_any = True
                            if (
                                rec.violation_after > 0
                                and not (rec.violation_after < rec.violation_before)
                            ):
                                gate_allowed_breaches += 1
                                day_gate_breaches += 1
                    if approved_any and idx + 1 < n_proposers:
                        c_view = gate.get_client_view(cid, day_bonds)

            # EOD telemetry & exact integer ledger reconciliation check (I12)
            day_total_nav = 0
            day_breached_clients = 0
            for cid in ledger.client_ids():
                assert ledger.reconcile_client(cid, day_bonds), (
                    f"Conservation failure on day={day}, client={cid}"
                )
                c_eod = ledger.get_client_for_gate(cid, write_token)
                nav = compute_nav_paise(c_eod, day_bonds)
                daily_nav_history[cid].append(nav)
                day_total_nav += nav
                if c_eod.compliance_state.value != "COMPLIANT":
                    day_breached_clients += 1

            daily_telemetry.append(
                DailyTelemetry(
                    day=day,
                    total_nav_paise=day_total_nav,
                    gate_allowed_breaches=day_gate_breaches,
                    passive_breaches=day_passive,
                    unresolvable_breaches=day_unresolvable,
                    clients_in_breach=day_breached_clients,
                )
            )

        oracle_report: OracleReplayReport | None = None
        if self._verify_with_oracle:
            oracle = FractionBreachOracle()
            full_rule_set = RuleSetConfig(
                rule_set_version=cfg.rule_set.rule_set_version,
                fee_bps=cfg.rule_set.fee_bps,
                cure_deadline_offset_days=cfg.rule_set.cure_deadline_offset_days,
                cure_exempt_from_turnover_cap=cfg.rule_set.cure_exempt_from_turnover_cap,
                enable_lowest_bucket_cap=cfg.rule_set.enable_lowest_bucket_cap,
                max_lowest_bucket_weight_bps=cfg.rule_set.max_lowest_bucket_weight_bps,
                lowest_bucket_ratings=cfg.rule_set.lowest_bucket_ratings,
                profile_allowed_ratings=cfg.rule_set.profile_allowed_ratings,
                sub_ig_ratings=cfg.rule_set.sub_ig_ratings,
            )
            oracle_report = oracle.verify_audit_history(
                initial_clients, audit_log.entries, daily_bonds_snapshots, full_rule_set
            )
            gate_allowed_breaches = oracle_report.gate_allowed_breaches

        final_clients = {cid: ledger.get_client_readonly_copy(cid) for cid in ledger.client_ids()}
        final_src = market.bonds if market is not None else day_bonds
        elapsed = time.perf_counter() - t0
        return SimulationResult(
            config=cfg,
            ledger=ledger,
            audit_log=audit_log,
            final_clients=final_clients,
            initial_clients=initial_clients,
            final_bonds={bid: replace(b) for bid, b in final_src.items()},
            decisions=decisions,
            drift_transitions=drift_transitions,
            daily_nav_history=daily_nav_history,
            daily_telemetry=daily_telemetry,
            gate_latencies_ns=list(gate.decision_latencies_ns),
            gate_allowed_breaches=gate_allowed_breaches,
            passive_breaches_count=passive_breaches_count,
            cure_durations_days=cure_durations_days,
            unresolvable_breaches_count=unresolvable_breaches_count,
            total_runtime_seconds=elapsed,
            oracle_report=oracle_report,
            market_tape=tuple(tape_entries),
        )
