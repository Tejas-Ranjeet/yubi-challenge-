"""Invariant I7: Every proposal gets one recorded decision; only APPROVED trades execute."""

from __future__ import annotations

from src.compliance.rules import RuleSetConfig
from src.domain.models import AuditEventType, DecisionType, Rating, ReasonCode
from tests.conftest import build_gate_harness, make_bond, make_client, make_proposal


def test_I7_every_proposal_has_single_decision_and_only_approved_execute() -> None:
    """I7: 1:1 mapping proposal -> DecisionRecord -> AuditEntry; REJECT gives zero delta."""
    b_ok = make_bond("B_OK", rating=Rating.AAA)
    b_bad = make_bond("B_BAD", rating=Rating.BB, globally_restricted=True)
    bonds = {"B_OK": b_ok, "B_BAD": b_bad}
    client = make_client("C1", cash_paise=10_000_000)
    gate, ledger, audit = build_gate_harness([client], bonds, RuleSetConfig(fee_bps=5))

    d_ok = gate.process_proposal(
        make_proposal(proposal_id="P_OK", client_id="C1", bond_id="B_OK", quantity=2), 0, bonds
    )
    snap_after_ok = ledger.get_client_readonly_copy("C1")

    d_bad = gate.process_proposal(
        make_proposal(proposal_id="P_BAD", client_id="C1", bond_id="B_BAD", quantity=2), 0, bonds
    )
    snap_after_bad = ledger.get_client_readonly_copy("C1")

    assert d_ok.decision == DecisionType.APPROVE
    assert d_ok.reason_code == ReasonCode.APPROVED
    assert d_ok.trade is not None
    assert d_ok.rule_set_version == "v1.0.0"
    assert d_ok.latency_ns >= 0

    assert d_bad.decision == DecisionType.REJECT
    assert d_bad.reason_code == ReasonCode.RESTRICTED_INSTRUMENT
    assert d_bad.trade is None
    assert d_bad.latency_ns >= 0
    assert len(gate.decision_latencies_ns) == 2
    assert sum(gate.decision_latencies_ns) > 0
    assert snap_after_bad == snap_after_ok

    prop_entries = [e for e in audit.entries if e.event_type == AuditEventType.PROPOSAL_DECISION]
    assert len(prop_entries) == 2
    assert [e.proposal_id for e in prop_entries] == ["P_OK", "P_BAD"]
