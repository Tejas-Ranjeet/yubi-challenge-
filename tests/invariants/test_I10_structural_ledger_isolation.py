"""Invariant I10: Agents cannot write to the ledger (enforced structurally)."""

from __future__ import annotations

from dataclasses import FrozenInstanceError
from decimal import Decimal

import pytest

from src.domain.exceptions import UnauthorizedLedgerWriteError
from src.domain.models import ReasonCode, Side, Trade
from src.domain.views import build_client_view, build_market_view
from src.ledger.audit import AuditLog
from src.ledger.ledger import Ledger, _GateWriteToken
from tests.conftest import make_bond, make_client


def test_I10_agents_cannot_write_to_ledger_structurally() -> None:
    """I10: Direct Ledger writes without gate token fail; agent views are strictly immutable."""
    bond = make_bond("B1")
    client = make_client("C1")
    audit = AuditLog()
    ledger, _ = Ledger.create_with_gate_token([client], audit)

    forged_token = _GateWriteToken()
    fake_trade = Trade(
        trade_id="T1",
        day=0,
        proposal_id="P1",
        agent_name="rogue_agent",
        client_id="C1",
        bond_id="B1",
        side=Side.BUY,
        quantity=1,
        execution_price_paise=100_000,
        notional_paise=100_000,
        fee_paise=0,
    )
    with pytest.raises(UnauthorizedLedgerWriteError):
        ledger.apply_approved_trade(fake_trade, forged_token)

    with pytest.raises(UnauthorizedLedgerWriteError):
        ledger.apply_coupon_or_redemption(
            day=0,
            client_id="C1",
            bond_id="B1",
            cash_delta_paise=1000,
            redeem_all_units=False,
            reason_code=ReasonCode.COUPON_PAID,
            rule_set_version="v1.0.0",
            token=forged_token,
        )

    c_view = build_client_view(client, 10_000_000, 10_000_000, 0)
    m_view = build_market_view(0, Decimal("650"), {"B1": bond}, {})
    with pytest.raises((FrozenInstanceError, TypeError)):
        c_view.cash_paise = 0  # type: ignore[misc]
    with pytest.raises(TypeError):
        c_view.positions["B1"] = 999  # type: ignore[index]
    with pytest.raises(TypeError):
        m_view.bonds["B1"] = bond  # type: ignore[index]
    with pytest.raises(FrozenInstanceError):
        m_view.bonds["B1"].clean_price_paise = 1  # type: ignore[misc]

    # Mutating a defensive ledger copy must never affect authoritative ledger state
    def_copy = ledger.get_client_readonly_copy("C1")
    def_copy.cash_paise = 0
    assert ledger.get_client_readonly_copy("C1").cash_paise == 10_000_000
