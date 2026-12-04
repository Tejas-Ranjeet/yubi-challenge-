"""Hypothesis property-based tests for compliance invariants, order-independence, and replay."""

from __future__ import annotations

from copy import deepcopy

from hypothesis import given, settings
from hypothesis import strategies as st

from src.compliance.evaluator import evaluate_client_compliance
from src.compliance.gate import ComplianceGate
from src.compliance.rules import RuleSetConfig
from src.domain.models import (
    Bond,
    DecisionType,
    Rating,
    RiskProfile,
    Sector,
    Side,
)
from src.domain.money import within_bps_cap
from src.ledger.audit import AuditLog
from src.ledger.ledger import Ledger
from tests.conftest import build_gate_harness, make_bond, make_client, make_proposal


def _sample_universe() -> dict[str, Bond]:
    return {
        "B1": make_bond(
            "B1",
            issuer_id="ISS1",
            sector=Sector.BANKING,
            rating=Rating.AAA,
            daily_volume_limit=60,
            dirty_price_paise=100_000,
            clean_price_paise=100_000,
        ),
        "B2": make_bond(
            "B2",
            issuer_id="ISS1",
            sector=Sector.BANKING,
            rating=Rating.AA,
            daily_volume_limit=60,
            dirty_price_paise=98_500,
            clean_price_paise=98_500,
        ),
        "B3": make_bond(
            "B3",
            issuer_id="ISS2",
            sector=Sector.NBFC,
            rating=Rating.BBB,
            daily_volume_limit=40,
            dirty_price_paise=95_000,
            clean_price_paise=95_000,
        ),
        "B4": make_bond(
            "B4",
            issuer_id="ISS3",
            sector=Sector.POWER,
            rating=Rating.BB,
            daily_volume_limit=30,
            dirty_price_paise=90_000,
            clean_price_paise=90_000,
        ),
        "B5": make_bond(
            "B5",
            issuer_id="ISS4",
            sector=Sector.INFRA,
            rating=Rating.AA_PLUS,
            daily_volume_limit=50,
            dirty_price_paise=102_000,
            clean_price_paise=102_000,
            globally_restricted=True,
        ),
    }


# Pinned Hypothesis settings: derandomize=True ensures exact CI reproducibility across runs;
# max_examples=30 balances exhaustive edge/permutation coverage with fast runtime (<5s).
@settings(max_examples=30, deadline=None, derandomize=True)
@given(
    fee_bps=st.integers(min_value=0, max_value=100),
    steps=st.lists(
        st.tuples(
            st.integers(min_value=0, max_value=1),  # client index
            st.sampled_from(["B1", "B2", "B3", "B4", "B5", "UNKNOWN"]),
            st.sampled_from([Side.BUY, Side.SELL]),
            st.integers(min_value=0, max_value=35),
        ),
        min_size=1,
        max_size=25,
    ),
)
def test_prop_random_proposal_sequence_never_breaches_I1_to_I6(
    fee_bps: int,
    steps: list[tuple[int, str, Side, int]],
) -> None:
    """Property: Any random proposal stream through ComplianceGate yields zero I1-I6 violations."""
    bonds = _sample_universe()
    c0 = make_client(
        "C0",
        risk_profile=RiskProfile.CONSERVATIVE,
        max_issuer_weight_bps=2500,
        max_sector_weight_bps=3500,
        daily_turnover_cap_bps=6000,
        cash_paise=10_000_000,
    )
    c1 = make_client(
        "C1",
        risk_profile=RiskProfile.AGGRESSIVE,
        max_issuer_weight_bps=2500,
        max_sector_weight_bps=4000,
        max_sub_ig_weight_bps=1500,
        daily_turnover_cap_bps=6000,
        cash_paise=10_000_000,
    )
    cfg = RuleSetConfig(fee_bps=fee_bps)
    gate, ledger, _ = build_gate_harness([c0, c1], bonds, cfg, day=0)

    cids = ("C0", "C1")
    bond_vol_used: dict[str, int] = {bid: 0 for bid in bonds}
    client_turn_used: dict[str, int] = {"C0": 0, "C1": 0}
    start_nav = {"C0": 10_000_000, "C1": 10_000_000}

    for idx, (c_idx, bid, side, qty) in enumerate(steps):
        cid = cids[c_idx]
        rec = gate.process_proposal(
            make_proposal(
                proposal_id=f"PROP_{idx}", client_id=cid, bond_id=bid, side=side, quantity=qty
            ),
            0,
            bonds,
        )
        if rec.decision == DecisionType.APPROVE and rec.trade is not None:
            bond_vol_used[bid] += rec.trade.quantity
            client_turn_used[cid] += rec.trade.notional_paise

        snap = ledger.get_client_readonly_copy(cid)
        report = evaluate_client_compliance(snap, bonds, cfg)
        assert report.is_compliant is True
        assert snap.cash_paise >= 0
        assert all(p.quantity >= 0 for p in snap.positions.values())
        assert within_bps_cap(client_turn_used[cid], start_nav[cid], snap.daily_turnover_cap_bps)
        for b_id, used in bond_vol_used.items():
            assert used <= bonds[b_id].daily_volume_limit


# Pinned Hypothesis settings: derandomize=True ensures exact CI reproducibility across runs;
# max_examples=30 balances exhaustive edge/permutation coverage with fast runtime (<5s).
@settings(max_examples=30, deadline=None, derandomize=True)
@given(data=st.data())
def test_prop_batch_shuffle_order_independence_no_breach(data: st.DataObject) -> None:
    """Property: No permutation of individually valid proposals yields any I1-I6 breach."""
    bonds = {
        "B1": make_bond(
            "B1",
            issuer_id="ISS1",
            sector=Sector.BANKING,
            rating=Rating.AAA,
            daily_volume_limit=30,
            dirty_price_paise=100_000,
            clean_price_paise=100_000,
        ),
        "B2": make_bond(
            "B2",
            issuer_id="ISS1",
            sector=Sector.BANKING,
            rating=Rating.AA,
            daily_volume_limit=30,
            dirty_price_paise=100_000,
            clean_price_paise=100_000,
        ),
        "B3": make_bond(
            "B3",
            issuer_id="ISS2",
            sector=Sector.BANKING,
            rating=Rating.AAA,
            daily_volume_limit=30,
            dirty_price_paise=100_000,
            clean_price_paise=100_000,
        ),
        "B4": make_bond(
            "B4",
            issuer_id="ISS3",
            sector=Sector.POWER,
            rating=Rating.AA_PLUS,
            daily_volume_limit=30,
            dirty_price_paise=100_000,
            clean_price_paise=100_000,
        ),
    }
    base_client = make_client(
        "C1",
        risk_profile=RiskProfile.MODERATE,
        max_issuer_weight_bps=2500,
        max_sector_weight_bps=3500,
        daily_turnover_cap_bps=5000,
        cash_paise=10_000_000,
    )
    cfg = RuleSetConfig(fee_bps=5)

    # Candidate proposals where each one is individually valid on the initial state,
    # while combinations collide on issuer, sector, turnover, and liquidity caps.
    candidates = [
        make_proposal(proposal_id="P1", client_id="C1", bond_id="B1", quantity=18),
        make_proposal(proposal_id="P2", client_id="C1", bond_id="B2", quantity=15),
        make_proposal(proposal_id="P3", client_id="C1", bond_id="B3", quantity=18),
        make_proposal(proposal_id="P4", client_id="C1", bond_id="B4", quantity=20),
        make_proposal(proposal_id="P5", client_id="C1", bond_id="B1", quantity=12),
    ]
    # Verify each candidate is individually valid against a fresh initial state
    for cand in candidates:
        g_single, _, _ = build_gate_harness([deepcopy(base_client)], bonds, cfg, day=0)
        assert g_single.process_proposal(cand, 0, bonds).decision == DecisionType.APPROVE

    perm_a = data.draw(st.permutations(candidates))
    perm_b = data.draw(st.permutations(candidates))

    for perm in (perm_a, perm_b):
        gate, ledger, _ = build_gate_harness([deepcopy(base_client)], bonds, cfg, day=0)
        for prop in perm:
            gate.process_proposal(prop, 0, bonds)
            snap = ledger.get_client_readonly_copy("C1")
            assert evaluate_client_compliance(snap, bonds, cfg).is_compliant is True
            assert snap.cash_paise >= 0


# max_examples=25 keeps deep stateful replay checks bounded within fast test execution.
@settings(max_examples=25, deadline=None, derandomize=True)
@given(
    fee_bps=st.integers(min_value=0, max_value=50),
    steps=st.lists(
        st.tuples(
            st.sampled_from(["B1", "B2", "B3"]),
            st.sampled_from([Side.BUY, Side.SELL]),
            st.integers(min_value=1, max_value=15),
        ),
        min_size=1,
        max_size=20,
    ),
)
def test_prop_audit_replay_roundtrip(
    fee_bps: int,
    steps: list[tuple[str, Side, int]],
) -> None:
    """Property: Replaying AuditLog reproduces final cash, positions, fees, and states."""
    bonds = {
        "B1": make_bond(
            "B1",
            issuer_id="I1",
            sector=Sector.BANKING,
            rating=Rating.AAA,
            dirty_price_paise=100_000,
            clean_price_paise=100_000,
        ),
        "B2": make_bond(
            "B2",
            issuer_id="I2",
            sector=Sector.POWER,
            rating=Rating.AA,
            dirty_price_paise=105_000,
            clean_price_paise=105_000,
        ),
        "B3": make_bond(
            "B3",
            issuer_id="I3",
            sector=Sector.INFRA,
            rating=Rating.A,
            dirty_price_paise=95_000,
            clean_price_paise=95_000,
        ),
    }
    initial = make_client(
        "C1",
        risk_profile=RiskProfile.MODERATE,
        max_issuer_weight_bps=4000,
        max_sector_weight_bps=6000,
        daily_turnover_cap_bps=9000,
        cash_paise=10_000_000,
    )
    initial_copy = deepcopy(initial)

    cfg = RuleSetConfig(fee_bps=fee_bps)
    audit = AuditLog()
    ledger, token = Ledger.create_with_gate_token([initial], audit)
    gate = ComplianceGate(ledger, token, cfg)
    gate.begin_trading_day(0, bonds)

    for idx, (bid, side, qty) in enumerate(steps):
        gate.process_proposal(
            make_proposal(
                proposal_id=f"R_{idx}", client_id="C1", bond_id=bid, side=side, quantity=qty
            ),
            0,
            bonds,
        )

    assert audit.verify().valid is True
    replayed = audit.replay({"C1": initial_copy})
    final_snap = ledger.get_client_readonly_copy("C1")

    assert replayed["C1"].cash_paise == final_snap.cash_paise
    assert replayed["C1"].cumulative_fees_paise == final_snap.cumulative_fees_paise
    assert replayed["C1"].compliance_state == final_snap.compliance_state
    assert {k: v.quantity for k, v in replayed["C1"].positions.items()} == {
        k: v.quantity for k, v in final_snap.positions.items()
    }


# Pinned Hypothesis settings: derandomize=True ensures exact CI reproducibility across runs;
# max_examples=30 balances exhaustive edge/permutation coverage with fast runtime (<5s).
@settings(max_examples=30, deadline=None, derandomize=True)
@given(
    fee_bps=st.integers(min_value=0, max_value=250),
    steps=st.lists(
        st.tuples(
            st.sampled_from(["B1", "B2"]),
            st.sampled_from([Side.BUY, Side.SELL]),
            st.integers(min_value=1, max_value=20),
        ),
        min_size=1,
        max_size=25,
    ),
)
def test_prop_conservation_after_random_trades(
    fee_bps: int,
    steps: list[tuple[str, Side, int]],
) -> None:
    """Property: Integer conservation (cash + marked holdings + fees) holds after every trade."""
    bonds = {
        "B1": make_bond(
            "B1",
            issuer_id="I1",
            sector=Sector.BANKING,
            dirty_price_paise=101_347,
            clean_price_paise=100_000,
            accrued_interest_paise=1_347,
        ),
        "B2": make_bond(
            "B2",
            issuer_id="I2",
            sector=Sector.POWER,
            dirty_price_paise=97_813,
            clean_price_paise=97_000,
            accrued_interest_paise=813,
        ),
    }
    client = make_client(
        "C1",
        max_issuer_weight_bps=5000,
        max_sector_weight_bps=8000,
        daily_turnover_cap_bps=10_000,
        cash_paise=20_000_000,
    )
    gate, ledger, _ = build_gate_harness([client], bonds, RuleSetConfig(fee_bps=fee_bps), day=0)

    def conserved_sum() -> int:
        s = ledger.get_client_readonly_copy("C1")
        holdings_mtm = sum(
            p.quantity * (bonds[bid].dirty_price_paise or 0) for bid, p in s.positions.items()
        )
        return s.cash_paise + holdings_mtm + s.cumulative_fees_paise

    baseline = conserved_sum()
    for idx, (bid, side, qty) in enumerate(steps):
        gate.process_proposal(
            make_proposal(
                proposal_id=f"C_{idx}", client_id="C1", bond_id=bid, side=side, quantity=qty
            ),
            0,
            bonds,
        )
        assert conserved_sum() == baseline
        assert ledger.reconcile_client("C1", bonds) is True
