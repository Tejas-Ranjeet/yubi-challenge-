"""Invariant I13: Audit log is append-only, hash-chained, and tamper-detected."""

from __future__ import annotations

from dataclasses import replace

from src.compliance.rules import RuleSetConfig
from src.domain.models import DecisionType
from tests.conftest import build_gate_harness, make_bond, make_client, make_proposal


def test_I13_audit_log_append_only_hash_chained_and_tamper_detected() -> None:
    """I13: Verify required audit fields, SHA-256 chaining, and tamper detection."""
    bonds = {"B1": make_bond("B1")}
    client = make_client("C1")
    gate, _, audit = build_gate_harness([client], bonds, RuleSetConfig(fee_bps=5))

    gate.process_proposal(
        make_proposal(proposal_id="P1", client_id="C1", bond_id="B1", quantity=1), 0, bonds
    )
    gate.process_proposal(
        make_proposal(proposal_id="P2", client_id="C1", bond_id="B1", quantity=1), 0, bonds
    )

    assert len(audit.entries) == 2
    assert audit.entries[0].prev_hash == audit.GENESIS_HASH
    assert audit.entries[1].prev_hash == audit.entries[0].entry_hash
    for entry in audit.entries:
        assert entry.client_id == "C1"
        assert entry.rule_set_version == "v1.0.0"
        assert entry.decision in {DecisionType.APPROVE, DecisionType.REJECT, DecisionType.RECORDED}
        assert entry.reason_code is not None

    assert audit.verify().valid is True

    # Tampering internal entry attribute breaks verification
    tampered = replace(audit.entries[0], quantity=999)
    audit._entries[0] = tampered
    res = audit.verify()
    assert res.valid is False
    assert res.error_seq == 0
