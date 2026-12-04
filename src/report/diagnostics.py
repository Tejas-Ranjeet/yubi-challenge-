"""Audit verification, replay comparison, and plain-language proposal explanation."""

from __future__ import annotations

import json
from pathlib import Path
from typing import cast

from src.domain.models import (
    AuditEntry,
    ClientAccount,
    Position,
    ReasonCode,
    RiskProfile,
)
from src.domain.money import canonical_decimal
from src.engine.orchestrator import SimulationResult
from src.ledger.audit import AuditLog
from src.ledger.ledger import hash_client_accounts

_RULE_CHAIN: tuple[tuple[str, str, frozenset[ReasonCode]], ...] = (
    (
        "R0",
        "Integrity (known client/bond, qty>0, active, non-defaulted, valid finite price)",
        frozenset(
            {
                ReasonCode.UNKNOWN_CLIENT,
                ReasonCode.UNKNOWN_BOND,
                ReasonCode.INVALID_QUANTITY,
                ReasonCode.BOND_MATURED,
                ReasonCode.BOND_DEFAULTED,
                ReasonCode.INVALID_PRICE,
            }
        ),
    ),
    (
        "R1",
        "Restricted Instrument Policy (blocks BUYs on global/client restricted lists)",
        frozenset({ReasonCode.RESTRICTED_INSTRUMENT}),
    ),
    (
        "R2",
        "Cash & Holdings Sufficiency (non-negative cash with fee, no short selling)",
        frozenset({ReasonCode.INSUFFICIENT_CASH, ReasonCode.INSUFFICIENT_HOLDINGS}),
    ),
    (
        "R3",
        "Market Liquidity & Client Daily Turnover Caps",
        frozenset({ReasonCode.EXCEEDS_INSTRUMENT_LIQUIDITY, ReasonCode.EXCEEDS_TURNOVER_CAP}),
    ),
    (
        "R4",
        "Rating Eligibility, Sub-IG Bucket & Default-Aware Lowest-Bucket Caps",
        frozenset(
            {
                ReasonCode.RATING_NOT_ALLOWED,
                ReasonCode.SUB_IG_CAP_EXCEEDED,
                ReasonCode.LOWEST_BUCKET_CAP_EXCEEDED,
            }
        ),
    ),
    (
        "R5",
        "Single-Issuer & Sector Concentration Caps",
        frozenset({ReasonCode.MAX_ISSUER_WEIGHT_EXCEEDED, ReasonCode.MAX_SECTOR_WEIGHT_EXCEEDED}),
    ),
    (
        "R6",
        "Cure Buy-Freeze & Strictly-Reducing Violation Policy",
        frozenset(
            {
                ReasonCode.CLIENT_BUY_FROZEN,
                ReasonCode.INTRODUCES_NEW_BREACH,
                ReasonCode.NON_REDUCING_TRADE_IN_CURE,
            }
        ),
    ),
)

_REASON_EXPLANATIONS: dict[ReasonCode, str] = {
    ReasonCode.APPROVED: "All active rules R0..R6 passed; trade settled in Ledger.",
    ReasonCode.APPROVED_CURE: "All active rules R0..R6 passed as a violation-reducing cure trade.",
    ReasonCode.UNKNOWN_CLIENT: "Client identifier is missing from the Ledger.",
    ReasonCode.UNKNOWN_BOND: "Bond identifier is missing from the market snapshot.",
    ReasonCode.INVALID_QUANTITY: "Proposal quantity must be strictly positive.",
    ReasonCode.BOND_MATURED: "Bond has matured or reached its maturity day.",
    ReasonCode.BOND_DEFAULTED: "Bond is in DEFAULTED / rating D state.",
    ReasonCode.INVALID_PRICE: "Bond dirty price or YTM is missing, non-positive, or non-finite.",
    ReasonCode.RESTRICTED_INSTRUMENT: "BUY attempted on globally or client-restricted bond.",
    ReasonCode.INSUFFICIENT_CASH: "Client cash cannot cover trade notional plus integer fee.",
    ReasonCode.INSUFFICIENT_HOLDINGS: "SELL quantity exceeds client holdings (no short selling).",
    ReasonCode.EXCEEDS_INSTRUMENT_LIQUIDITY: "Quantity exceeds remaining daily instrument volume.",
    ReasonCode.EXCEEDS_TURNOVER_CAP: "Cumulative daily notional exceeds client turnover cap.",
    ReasonCode.RATING_NOT_ALLOWED: "Bond credit rating is disallowed for client risk profile.",
    ReasonCode.SUB_IG_CAP_EXCEEDED: "Post-trade exposure exceeds sub-investment-grade cap.",
    ReasonCode.LOWEST_BUCKET_CAP_EXCEEDED: "Post-trade exposure exceeds lowest-rated bucket cap.",
    ReasonCode.MAX_ISSUER_WEIGHT_EXCEEDED: "Post-trade exposure exceeds single-issuer cap.",
    ReasonCode.MAX_SECTOR_WEIGHT_EXCEEDED: "Post-trade exposure exceeds sector weight cap.",
    ReasonCode.CLIENT_BUY_FROZEN: "Client buys are frozen due to UNRESOLVABLE_BREACH.",
    ReasonCode.INTRODUCES_NEW_BREACH: "Trade introduces a new cap breach during CURE mode.",
    ReasonCode.NON_REDUCING_TRADE_IN_CURE: "Trade failed to strictly reduce violation magnitude.",
}


def _serialize_client_initial(client: ClientAccount) -> dict[str, object]:
    return {
        "client_id": client.client_id,
        "risk_profile": client.risk_profile.value,
        "max_issuer_weight_bps": client.max_issuer_weight_bps,
        "max_sector_weight_bps": client.max_sector_weight_bps,
        "max_sub_ig_weight_bps": client.max_sub_ig_weight_bps,
        "daily_turnover_cap_bps": client.daily_turnover_cap_bps,
        "restricted_bonds": sorted(client.restricted_bonds),
        "cash_paise": client.cash_paise,
        "initial_cash_paise": client.initial_cash_paise,
        "positions": [
            {
                "bond_id": bid,
                "quantity": pos.quantity,
                "cost_basis_paise": pos.cost_basis_paise,
            }
            for bid, pos in sorted(client.positions.items())
        ],
    }


def _deserialize_client_initial(raw: dict[str, object]) -> ClientAccount:
    pos_list = cast(list[dict[str, object]], raw.get("positions", []))
    positions = {
        str(p["bond_id"]): Position(
            bond_id=str(p["bond_id"]),
            quantity=int(cast(int, p["quantity"])),
            cost_basis_paise=int(cast(int, p["cost_basis_paise"])),
        )
        for p in pos_list
    }
    return ClientAccount(
        client_id=str(raw["client_id"]),
        risk_profile=RiskProfile(str(raw["risk_profile"])),
        max_issuer_weight_bps=int(cast(int, raw["max_issuer_weight_bps"])),
        max_sector_weight_bps=int(cast(int, raw["max_sector_weight_bps"])),
        max_sub_ig_weight_bps=int(cast(int, raw["max_sub_ig_weight_bps"])),
        daily_turnover_cap_bps=int(cast(int, raw["daily_turnover_cap_bps"])),
        restricted_bonds=frozenset(
            str(x) for x in cast(list[object], raw.get("restricted_bonds", []))
        ),
        cash_paise=int(cast(int, raw["cash_paise"])),
        initial_cash_paise=int(cast(int, raw["initial_cash_paise"])),
        positions=positions,
    )


def export_audit_bundle(res: SimulationResult, out_path: Path) -> None:
    """Export deterministic canonical audit bundle for offline verification & explainability."""
    out_path.parent.mkdir(parents=True, exist_ok=True)
    cfg = res.config
    payload = {
        "config": {
            "seed": cfg.seed,
            "num_clients": cfg.num_clients,
            "num_bonds": cfg.num_bonds,
            "horizon_days": cfg.horizon_days,
            "adversarial_attacks_per_client_day": cfg.adversarial_attacks_per_client_day,
            "proposer_soft_buffer_bps": cfg.proposer_soft_buffer_bps,
            "enable_liquidity_sizing": cfg.enable_liquidity_sizing,
            "liquidity_sizing_days": cfg.liquidity_sizing_days,
            "override_max_issuer_bps": cfg.override_max_issuer_bps,
            "override_max_sector_bps": cfg.override_max_sector_bps,
            "enable_lowest_bucket_cap": cfg.rule_set.enable_lowest_bucket_cap,
            "max_lowest_bucket_weight_bps": cfg.rule_set.max_lowest_bucket_weight_bps,
            "rule_set_version": cfg.rule_set.rule_set_version,
        },
        "initial_clients": [
            _serialize_client_initial(c)
            for _cid, c in sorted(res.initial_clients.items(), key=lambda kv: kv[0])
        ],
        "expected_audit_head": res.audit_log.head_hash,
        "expected_ledger_hash": res.ledger.state_hash(),
        "audit_jsonl": res.audit_log.to_canonical_jsonl(),
    }
    text = json.dumps(payload, sort_keys=True, indent=2, ensure_ascii=True, allow_nan=False)
    out_path.write_bytes((text + "\n").encode("utf-8"))


def verify_audit_bundle(path: Path) -> tuple[bool, str]:
    """Verify hash-chain continuity and ledger state-hash parity for a serialized audit bundle."""
    if not path.exists() or not path.is_file():
        return False, f"FAIL audit bundle not found: {path}"
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
        jsonl_text = str(raw["audit_jsonl"])
        expected_head = str(raw["expected_audit_head"])
        expected_ledger = str(raw["expected_ledger_hash"])
        initial_raw = cast(list[dict[str, object]], raw["initial_clients"])
        initial_clients = {
            c.client_id: c for c in (_deserialize_client_initial(item) for item in initial_raw)
        }
        audit_log = AuditLog.from_canonical_jsonl(jsonl_text)
    except (KeyError, TypeError, ValueError, OSError) as exc:
        return False, f"FAIL corrupt audit bundle {path}: {exc}"

    ver = audit_log.verify()
    if not ver.valid:
        return False, f"FAIL audit chain tampered at seq={ver.error_seq}: {ver.reason}"

    if audit_log.head_hash != expected_head:
        return (
            False,
            f"FAIL head hash mismatch: log={audit_log.head_hash} expected={expected_head}",
        )

    replayed = audit_log.replay(initial_clients)
    replayed_hash = hash_client_accounts(replayed)
    if replayed_hash != expected_ledger:
        return (
            False,
            f"FAIL ledger replay hash mismatch: replayed={replayed_hash} "
            f"expected={expected_ledger}",
        )

    return (
        True,
        f"PASS verify-audit: checked={ver.checked_entries} entries, "
        f"audit_head={audit_log.head_hash[:16]}..., ledger_hash={replayed_hash[:16]}... match",
    )


def format_entry_explanation(entry: AuditEntry) -> str:
    """Format a plain-language sequential rule chain R0..R6 and reason code for an AuditEntry."""
    side_str = entry.side.value if entry.side is not None else "N/A"
    lines = [
        f"Proposal: {entry.proposal_id} | Day={entry.day} | Client={entry.client_id} "
        f"| Agent={entry.agent_name}",
        f"Order: {side_str} {entry.quantity} x {entry.bond_id} "
        f"(exec_price={entry.execution_price_paise} paise, fee={entry.fee_paise} paise)",
        f"RuleSet: {entry.rule_set_version} | Decision={entry.decision.value} "
        f"| Reason={entry.reason_code.value}",
        f"Violation Magnitude: {canonical_decimal(entry.violation_before)} -> "
        f"{canonical_decimal(entry.violation_after)}",
        "Rule Chain:",
    ]

    failed = False
    is_baseline = entry.rule_set_version.startswith("baseline")
    for code, desc, codes in _RULE_CHAIN:
        if entry.reason_code in codes:
            lines.append(f"  [FAIL] {code}: {desc} -> {entry.reason_code.value}")
            failed = True
        elif failed:
            lines.append(f"  [SKIP] {code}: {desc} (short-circuited)")
        elif is_baseline and code in {"R1", "R3", "R4", "R5", "R6"}:
            lines.append(f"  [OFF ] {code}: {desc} (disabled in baseline RuleSetConfig)")
        else:
            lines.append(f"  [PASS] {code}: {desc}")

    detail = _REASON_EXPLANATIONS.get(entry.reason_code, entry.reason_code.value)
    lines.append(f"Outcome: {detail}")
    return "\n".join(lines)


def explain_proposal(path: Path, proposal_id: str) -> tuple[bool, str]:
    """Load audit bundle and render a plain-language explanation for proposal_id."""
    if not path.exists() or not path.is_file():
        return False, f"Audit bundle not found: {path}"
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
        audit_log = AuditLog.from_canonical_jsonl(str(raw["audit_jsonl"]))
    except (KeyError, ValueError, OSError) as exc:
        return False, f"Failed reading audit bundle {path}: {exc}"

    matches = [
        e for e in audit_log.entries if e.proposal_id == proposal_id
    ]
    if not matches:
        return False, f"Proposal {proposal_id!r} not found in {path}"
    return True, "\n\n".join(format_entry_explanation(m) for m in matches)
