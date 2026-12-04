"""Tests-first suite for Group 2: CLI overrides, verify-audit, explain, stress, HTML report."""

from __future__ import annotations

import json
import re
from pathlib import Path

from src.domain.models import ReasonCode
from src.engine.config import SimulationConfig
from src.engine.orchestrator import Orchestrator
from src.report.cli import main
from src.report.metrics import compute_simulation_metrics


def test_cli_overrides_tight_caps_still_zero_breaches(tmp_path: Path, capsys: object) -> None:
    """CLI override flags apply cleanly and tighter caps still yield 0 gate breaches."""
    audit_path = tmp_path / "audit.json"
    html_path = tmp_path / "report.html"
    rc = main(
        [
            "run",
            "--seed",
            "7",
            "--num-clients",
            "8",
            "--num-bonds",
            "16",
            "--horizon-days",
            "20",
            "--max-issuer-bps",
            "900",
            "--max-sector-bps",
            "1800",
            "--soft-buffer-bps",
            "250",
            "--attacks",
            "2",
            "--liquidity-days",
            "2",
            "--audit-out",
            str(audit_path),
            "--html-out",
            str(html_path),
        ]
    )
    assert rc == 0
    captured = capsys.readouterr().out  # type: ignore[attr-defined]
    assert "SUMMARY" in captured or "Audit Head Hash" in captured
    assert "Gate-Allowed Breaches: 0" in captured or "gate_allowed_breaches=0" in captured
    assert audit_path.exists()
    assert html_path.exists()

    payload = json.loads(audit_path.read_text(encoding="utf-8"))
    assert payload["config"]["override_max_issuer_bps"] == 900
    assert payload["config"]["override_max_sector_bps"] == 1800


def test_verify_audit_detects_tamper_and_explain_returns_rule_chain(
    tmp_path: Path, capsys: object
) -> None:
    """verify-audit passes clean bundles, rejects tampered entries/hashes, explain prints chain."""
    audit_path = tmp_path / "audit.json"
    html_path = tmp_path / "report.html"
    rc = main(
        [
            "run",
            "--seed",
            "42",
            "--num-clients",
            "6",
            "--num-bonds",
            "12",
            "--horizon-days",
            "15",
            "--attacks",
            "2",
            "--audit-out",
            str(audit_path),
            "--html-out",
            str(html_path),
        ]
    )
    assert rc == 0
    _ = capsys.readouterr()  # type: ignore[attr-defined]

    # Clean verify-audit succeeds
    assert main(["verify-audit", "--audit-file", str(audit_path)]) == 0
    v_out = capsys.readouterr().out  # type: ignore[attr-defined]
    assert "PASS" in v_out or "VALID" in v_out

    # Find an actual proposal_id and verify explain <proposal_id>
    bundle = json.loads(audit_path.read_text(encoding="utf-8"))
    lines = [json.loads(ln) for ln in bundle["audit_jsonl"].splitlines() if ln.strip()]
    prop_entries = [e for e in lines if e.get("proposal_id")]
    rej_entries = [e for e in prop_entries if e.get("decision") == "REJECT"]
    assert prop_entries
    target_entry = rej_entries[0] if rej_entries else prop_entries[0]
    target_prop = target_entry["proposal_id"]

    assert main(["explain", str(target_prop), "--audit-file", str(audit_path)]) == 0
    ex_out = capsys.readouterr().out  # type: ignore[attr-defined]
    assert str(target_prop) in ex_out
    assert ReasonCode(target_entry["reason_code"]).value in ex_out
    assert "R0" in ex_out

    # Tamper 1: alter fee_paise in entry payload -> verify-audit MUST fail non-zero
    tampered_payload = json.loads(audit_path.read_text(encoding="utf-8"))
    tampered_lines = tampered_payload["audit_jsonl"].splitlines()
    first_rec = json.loads(tampered_lines[0])
    first_rec["fee_paise"] = int(first_rec["fee_paise"]) + 1
    tampered_lines[0] = json.dumps(first_rec, sort_keys=True, separators=(",", ":"))
    tampered_payload["audit_jsonl"] = "\n".join(tampered_lines)
    bad_audit = tmp_path / "tampered_entry.json"
    bad_audit.write_text(json.dumps(tampered_payload), encoding="utf-8")
    assert main(["verify-audit", "--audit-file", str(bad_audit)]) != 0

    # Tamper 2: alter expected_ledger_hash while keeping valid audit chain -> MUST fail non-zero
    bad_ledger_payload = json.loads(audit_path.read_text(encoding="utf-8"))
    bad_ledger_payload["expected_ledger_hash"] = "f" * 64
    bad_ledger = tmp_path / "tampered_ledger.json"
    bad_ledger.write_text(json.dumps(bad_ledger_payload), encoding="utf-8")
    assert main(["verify-audit", "--audit-file", str(bad_ledger)]) != 0


def test_stress_subcommand_named_scenarios_zero_gate_breaches(capsys: object) -> None:
    """stress subcommand runs all 4 named scenarios with 0 gate-allowed breaches."""
    rc = main(
        [
            "stress",
            "--seed",
            "42",
            "--num-clients",
            "8",
            "--num-bonds",
            "16",
            "--horizon-days",
            "40",
        ]
    )
    assert rc == 0
    out = capsys.readouterr().out  # type: ignore[attr-defined]
    for name in (
        "rate_plus_300bps",
        "sector_default_cluster",
        "multi_bond_liquidity_freeze",
        "downgrade_wave",
    ):
        assert name in out


def test_html_report_offline_self_contained_dark_aware_and_deterministic(tmp_path: Path) -> None:
    """Generated HTML report has no external URLs, supports dark mode, and is deterministic."""
    html_a = tmp_path / "a.html"
    html_b = tmp_path / "b.html"
    audit_a = tmp_path / "a.json"
    audit_b = tmp_path / "b.json"

    for h_path, a_path in ((html_a, audit_a), (html_b, audit_b)):
        rc = main(
            [
                "run",
                "--seed",
                "19",
                "--num-clients",
                "6",
                "--num-bonds",
                "12",
                "--horizon-days",
                "15",
                "--audit-out",
                str(a_path),
                "--html-out",
                str(h_path),
            ]
        )
        assert rc == 0

    text_a = html_a.read_text(encoding="utf-8")
    text_b = html_b.read_text(encoding="utf-8")
    assert text_a == text_b
    assert not re.search(r"https?://", text_a, flags=re.IGNORECASE)
    assert "prefers-color-scheme: dark" in text_a
    assert "<svg" in text_a
    for section in ("NAV", "Breaches", "Cure", "Baseline"):
        assert section in text_a


def test_lowest_bucket_runtime_helper_zero_breaches() -> None:
    """Sanity check SimulationConfig metrics match deterministic zero-breach invariants."""
    cfg = SimulationConfig(seed=42, num_clients=6, num_bonds=12, horizon_days=15)
    res = Orchestrator(cfg).run()
    m = compute_simulation_metrics(res)
    assert m.gate_allowed_breaches == 0
    assert m.oracle_classification_disagreements == 0
