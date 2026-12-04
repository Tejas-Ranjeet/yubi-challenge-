"""Invariant I4: Restricted instruments block BUYs; SELLs of restricted holdings cure."""

from __future__ import annotations

from src.compliance.rules import RuleSetConfig
from src.domain.models import DecisionType, Position, ReasonCode, Side
from tests.conftest import build_gate_harness, make_bond, make_client, make_proposal


def test_I4_restricted_buy_blocked_and_sell_allowed_as_cure() -> None:
    """I4: R1 blocks BUYs on global/client restricted lists; SELLs of restricted holdings pass."""
    b_global = make_bond("B_GLOB", issuer_id="I1", globally_restricted=True)
    b_client_rest = make_bond("B_CREST", issuer_id="I2", globally_restricted=False)
    bonds = {"B_GLOB": b_global, "B_CREST": b_client_rest}

    client = make_client("C1", restricted_bonds=frozenset({"B_CREST"}), cash_paise=10_000_000)
    # Client already holds 5 units of B_CREST (e.g. newly restricted after acquisition)
    client.positions["B_CREST"] = Position(bond_id="B_CREST", quantity=5, cost_basis_paise=500_000)
    gate, ledger, _ = build_gate_harness([client], bonds, RuleSetConfig(fee_bps=5))

    d_glob_buy = gate.process_proposal(
        make_proposal(
            proposal_id="P1", client_id="C1", bond_id="B_GLOB", side=Side.BUY, quantity=1
        ),
        0,
        bonds,
    )
    assert d_glob_buy.decision == DecisionType.REJECT
    assert d_glob_buy.reason_code == ReasonCode.RESTRICTED_INSTRUMENT

    d_crest_buy = gate.process_proposal(
        make_proposal(
            proposal_id="P2", client_id="C1", bond_id="B_CREST", side=Side.BUY, quantity=1
        ),
        0,
        bonds,
    )
    assert d_crest_buy.decision == DecisionType.REJECT
    assert d_crest_buy.reason_code == ReasonCode.RESTRICTED_INSTRUMENT

    # Selling existing restricted holding must be allowed and count as cure
    d_crest_sell = gate.process_proposal(
        make_proposal(
            proposal_id="P3",
            client_id="C1",
            bond_id="B_CREST",
            side=Side.SELL,
            quantity=5,
            is_cure=True,
        ),
        0,
        bonds,
    )
    assert d_crest_sell.decision == DecisionType.APPROVE
    assert ledger.get_client_readonly_copy("C1").positions.get("B_CREST") is None
