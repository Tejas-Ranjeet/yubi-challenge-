"""Invariant I11: Determinism - same seed yields identical ledger hash and audit log."""

from __future__ import annotations

from src.engine.config import SimulationConfig
from src.engine.orchestrator import Orchestrator


def test_I11_determinism_same_seed_identical_ledger_and_audit_log() -> None:
    """I11: Independent full-horizon runs with identical config/seed match byte-for-byte."""
    cfg = SimulationConfig(seed=42, num_clients=20, num_bonds=30, horizon_days=504)
    res_a = Orchestrator(cfg).run()
    res_b = Orchestrator(cfg).run()

    assert res_a.ledger.state_hash() == res_b.ledger.state_hash()
    assert res_a.audit_log.head_hash == res_b.audit_log.head_hash
    assert res_a.audit_log.to_canonical_jsonl() == res_b.audit_log.to_canonical_jsonl()
    assert res_a.audit_log.verify().valid is True
