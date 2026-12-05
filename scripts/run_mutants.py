"""Mutation harness verifying rules R0..R6, caps, cache invalidation, and gate token."""

from __future__ import annotations

import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
GATE_PATH = ROOT / "src" / "compliance" / "gate.py"
EVAL_PATH = ROOT / "src" / "compliance" / "evaluator.py"
HEUR_PATH = ROOT / "src" / "agents" / "heuristics.py"
LEDGER_PATH = ROOT / "src" / "ledger" / "ledger.py"


def run_pytest(targets: list[str]) -> tuple[bool, list[str]]:
    """Run pytest cleanly against target paths and return (killed, summary_lines)."""
    cmd = [sys.executable, "-m", "pytest", "-q", "--tb=no", *targets]
    proc = subprocess.run(cmd, cwd=ROOT, capture_output=True, text=True, check=False)
    lines = [
        ln.strip()
        for ln in (proc.stdout + "\n" + proc.stderr).splitlines()
        if "FAILED" in ln or "ERROR" in ln or "passed" in ln or "failed" in ln
    ]
    return proc.returncode != 0, lines


def apply_and_test(
    name: str,
    file_path: Path,
    orig_bytes: bytes,
    replacements: list[tuple[str, str]],
    pytest_targets: list[str],
) -> bool:
    """Apply exact single-occurrence mutation, run targeted pytest, and restore file bytes."""
    text = orig_bytes.decode("utf-8")
    for old, new in replacements:
        cnt = text.count(old)
        if cnt != 1:
            raise AssertionError(f"Mutant {name}: expected 1 match for {old!r}, got {cnt}")
        text = text.replace(old, new, 1)
    try:
        file_path.write_bytes(text.encode("utf-8"))
        killed, summary_lines = run_pytest(pytest_targets)
    finally:
        file_path.write_bytes(orig_bytes)

    status = "KILLED" if killed else "SURVIVED"
    print(f"[{status}] {name}", flush=True)
    for ln in summary_lines[-3:]:
        print(f"   {ln}", flush=True)
    return killed


def main() -> int:
    """Execute rule, boundary, and hardening mutants and verify 100% kill rate."""
    gate_orig = GATE_PATH.read_bytes()
    eval_orig = EVAL_PATH.read_bytes()
    heur_orig = HEUR_PATH.read_bytes()
    ledger_orig = LEDGER_PATH.read_bytes()

    inv_targets = [
        "tests/invariants/",
        "tests/unit/test_rule_priority_and_reason_codes.py",
        "tests/unit/test_group1_upgrades.py",
        "-k",
        "not test_determinism_flags_off_matches_baseline_v1",
    ]
    upg_targets = ["tests/unit/test_group1_upgrades.py", "-k", "not test_determinism_flags_off"]
    bnd_targets = [
        "tests/adversarial/test_adversarial_scenarios.py",
        "-k",
        "test_adv_exact_cap_boundaries_inclusive",
    ]
    low_bnd_targets = ["tests/unit/test_group1_upgrades.py", "-k", "test_lowest_bucket_cap"]
    cache_targets = [
        "tests/unit/test_hardening_generalization.py",
        "-k",
        "test_cache_pre_report_invalidated",
    ]
    i10_targets = ["tests/invariants/test_I10_structural_ledger_isolation.py"]

    turn_check = (
        "                if not within_bps_cap("
        "used_turn + notional, sod_nav, client.daily_turnover_cap_bps):"
    )
    turn_mut = (
        "                if False and not within_bps_cap("
        "used_turn + notional, sod_nav, client.daily_turnover_cap_bps):"
    )

    r_mutants: list[tuple[str, Path, bytes, list[tuple[str, str]], list[str]]] = [
        (
            "R0_integrity_guards",
            GATE_PATH,
            gate_orig,
            [
                (
                    "        if proposal.quantity <= 0:",
                    "        if False and proposal.quantity <= 0:",
                ),
                (
                    "        if bond.status == BondStatus.MATURED or day >= bond.maturity_day:",
                    "        if False and ("
                    "bond.status == BondStatus.MATURED or day >= bond.maturity_day):",
                ),
                (
                    "        if bond.status == BondStatus.DEFAULTED or bond.rating == Rating.D:",
                    "        if False and ("
                    "bond.status == BondStatus.DEFAULTED or bond.rating == Rating.D):",
                ),
                (
                    "            or bond.dirty_price_paise <= 0",
                    "            or False and (bond.dirty_price_paise <= 0)",
                ),
            ],
            inv_targets,
        ),
        (
            "R1_restricted_buys",
            GATE_PATH,
            gate_orig,
            [
                (
                    "            self._rule_set.enable_r1_restricted",
                    "            False and self._rule_set.enable_r1_restricted",
                ),
            ],
            inv_targets,
        ),
        (
            "R2a_cash_sufficiency",
            GATE_PATH,
            gate_orig,
            [
                (
                    "            if client.cash_paise < notional + fee:",
                    "            if False and client.cash_paise < notional + fee:",
                ),
            ],
            inv_targets,
        ),
        (
            "R2b_short_selling",
            GATE_PATH,
            gate_orig,
            [
                (
                    "            if held is None or held.quantity < proposal.quantity:",
                    "            if held is None or ("
                    "False and held.quantity < proposal.quantity):",
                ),
            ],
            inv_targets,
        ),
        (
            "R3a_instrument_liquidity",
            GATE_PATH,
            gate_orig,
            [
                (
                    "            if used_vol + proposal.quantity > bond.daily_volume_limit:",
                    "            if False and "
                    "used_vol + proposal.quantity > bond.daily_volume_limit:",
                ),
            ],
            inv_targets,
        ),
        ("R3b_turnover_cap", GATE_PATH, gate_orig, [(turn_check, turn_mut)], inv_targets),
        (
            "R4_rating_and_sub_ig",
            GATE_PATH,
            gate_orig,
            [
                (
                    "        if self._rule_set.enable_r4_rating:",
                    "        if False and self._rule_set.enable_r4_rating:",
                ),
            ],
            inv_targets,
        ),
        (
            "R4_lowest_bucket_cap",
            GATE_PATH,
            gate_orig,
            [
                (
                    "            if self._rule_set.enable_lowest_bucket_cap:",
                    "            if False and self._rule_set.enable_lowest_bucket_cap:",
                ),
            ],
            upg_targets,
        ),
        (
            "R5_issuer_sector_concentration",
            GATE_PATH,
            gate_orig,
            [
                (
                    "        if self._rule_set.enable_r5_concentration:",
                    "        if False and self._rule_set.enable_r5_concentration:",
                ),
            ],
            inv_targets,
        ),
        (
            "R6a_buy_frozen",
            GATE_PATH,
            gate_orig,
            [
                (
                    "            if proposal.side == Side.BUY and client.buy_frozen:",
                    "            if False and proposal.side == Side.BUY and client.buy_frozen:",
                ),
            ],
            inv_targets,
        ),
        (
            "R6b_cure_reducing_only",
            GATE_PATH,
            gate_orig,
            [
                (
                    '            if pre_v > Decimal("0"):',
                    '            if False and pre_v > Decimal("0"):',
                ),
            ],
            inv_targets,
        ),
        (
            "L1_liquidity_sizing_days",
            HEUR_PATH,
            heur_orig,
            [
                (
                    "    if liquidity_sizing_days is not None and liquidity_sizing_days > 0:",
                    "    if False and "
                    "liquidity_sizing_days is not None and liquidity_sizing_days > 0:",
                ),
            ],
            upg_targets,
        ),
    ]

    print("=== RULE & UPGRADE MUTANTS (10 core R0..R6b + 2 upgrade) ===", flush=True)
    r_killed = sum(1 for args in r_mutants if apply_and_test(*args))
    print(f"Rule/Upgrade Mutants Summary: {r_killed}/{len(r_mutants)} killed\n", flush=True)

    sub_ig_orig = (
        "if sub_ig_paise > 0 and sub_ig_paise * BPS_DENOMINATOR "
        "> client.max_sub_ig_weight_bps * nav:"
    )
    sub_ig_lt = (
        "if sub_ig_paise > 0 and sub_ig_paise * BPS_DENOMINATOR "
        ">= client.max_sub_ig_weight_bps * nav:"
    )
    sub_ig_over = (
        "if sub_ig_paise > 0 and (sub_ig_paise - 1) * BPS_DENOMINATOR "
        "> client.max_sub_ig_weight_bps * nav:"
    )
    low_orig = (
        "and lowest_bucket_paise * BPS_DENOMINATOR "
        "> rule_set.max_lowest_bucket_weight_bps * nav"
    )
    low_lt = (
        "and lowest_bucket_paise * BPS_DENOMINATOR "
        ">= rule_set.max_lowest_bucket_weight_bps * nav"
    )
    low_over = (
        "and (lowest_bucket_paise - 1) * BPS_DENOMINATOR "
        "> rule_set.max_lowest_bucket_weight_bps * nav"
    )
    turn_b_orig = (
        "if not within_bps_cap(used_turn + notional, sod_nav, client.daily_turnover_cap_bps):"
    )
    turn_b_lt = (
        "if (used_turn + notional) * 10_000 >= client.daily_turnover_cap_bps * sod_nav:"
    )
    turn_b_over = (
        "if not within_bps_cap("
        "max(0, used_turn + notional - 1), sod_nav, client.daily_turnover_cap_bps):"
    )

    b_mutants: list[tuple[str, Path, bytes, list[tuple[str, str]], list[str]]] = [
        (
            "B01_issuer_cap_lt_instead_of_le",
            EVAL_PATH,
            eval_orig,
            [
                (
                    "if iss_val * BPS_DENOMINATOR > iss_cap_nav:",
                    "if iss_val * BPS_DENOMINATOR >= iss_cap_nav:",
                )
            ],
            bnd_targets,
        ),
        (
            "B02_issuer_cap_allow_1_over",
            EVAL_PATH,
            eval_orig,
            [
                (
                    "if iss_val * BPS_DENOMINATOR > iss_cap_nav:",
                    "if (iss_val - 1) * BPS_DENOMINATOR > iss_cap_nav:",
                )
            ],
            bnd_targets,
        ),
        (
            "B03_sector_cap_lt_instead_of_le",
            EVAL_PATH,
            eval_orig,
            [
                (
                    "if sec_val * BPS_DENOMINATOR > sec_cap_nav:",
                    "if sec_val * BPS_DENOMINATOR >= sec_cap_nav:",
                )
            ],
            bnd_targets,
        ),
        (
            "B04_sector_cap_allow_1_over",
            EVAL_PATH,
            eval_orig,
            [
                (
                    "if sec_val * BPS_DENOMINATOR > sec_cap_nav:",
                    "if (sec_val - 1) * BPS_DENOMINATOR > sec_cap_nav:",
                )
            ],
            bnd_targets,
        ),
        (
            "B05_sub_ig_cap_lt_instead_of_le",
            EVAL_PATH,
            eval_orig,
            [(sub_ig_orig, sub_ig_lt)],
            bnd_targets,
        ),
        (
            "B06_sub_ig_cap_allow_1_over",
            EVAL_PATH,
            eval_orig,
            [(sub_ig_orig, sub_ig_over)],
            bnd_targets,
        ),
        (
            "B07_turnover_cap_lt_instead_of_le",
            GATE_PATH,
            gate_orig,
            [(turn_b_orig, turn_b_lt)],
            bnd_targets,
        ),
        (
            "B08_turnover_cap_allow_1_over",
            GATE_PATH,
            gate_orig,
            [(turn_b_orig, turn_b_over)],
            bnd_targets,
        ),
        (
            "B09_liquidity_cap_lt_instead_of_le",
            GATE_PATH,
            gate_orig,
            [
                (
                    "if used_vol + proposal.quantity > bond.daily_volume_limit:",
                    "if used_vol + proposal.quantity >= bond.daily_volume_limit:",
                )
            ],
            bnd_targets,
        ),
        (
            "B10_liquidity_cap_allow_1_over",
            GATE_PATH,
            gate_orig,
            [
                (
                    "if used_vol + proposal.quantity > bond.daily_volume_limit:",
                    "if used_vol + proposal.quantity > bond.daily_volume_limit + 1:",
                )
            ],
            bnd_targets,
        ),
        (
            "B11_cash_fee_cap_lt_instead_of_le",
            GATE_PATH,
            gate_orig,
            [
                (
                    "if client.cash_paise < notional + fee:",
                    "if client.cash_paise <= notional + fee:",
                )
            ],
            bnd_targets,
        ),
        (
            "B12_cash_fee_cap_allow_1_over",
            GATE_PATH,
            gate_orig,
            [
                (
                    "if client.cash_paise < notional + fee:",
                    "if client.cash_paise + 1 < notional + fee:",
                )
            ],
            bnd_targets,
        ),
        (
            "B13_lowest_bucket_lt_instead_of_le",
            EVAL_PATH,
            eval_orig,
            [(low_orig, low_lt)],
            low_bnd_targets,
        ),
        (
            "B14_lowest_bucket_allow_1_over",
            EVAL_PATH,
            eval_orig,
            [(low_orig, low_over)],
            low_bnd_targets,
        ),
    ]

    print("=== BOUNDARY MUTANTS (12 core B01..B12 + 2 upgrade) ===", flush=True)
    b_killed = sum(1 for args in b_mutants if apply_and_test(*args))
    print(f"Boundary Mutants Summary: {b_killed}/{len(b_mutants)} killed\n", flush=True)

    gate_tok_sig = (
        "    def get_client_for_gate(self, client_id: str, token: _GateWriteToken) "
        '-> ClientAccount:\n        """Token-protected read handle for '
        'ComplianceGate/Orchestrator hot paths (never mutate)."""\n'
    )
    hard_mutants: list[tuple[str, Path, bytes, list[tuple[str, str]], list[str]]] = [
        (
            "H01_cache_day_roll_invalidation",
            GATE_PATH,
            gate_orig,
            [
                (
                    "        self._pre_report_cache.clear()\n"
                    "        self._start_of_day_nav_paise",
                    "        # mutant: stale cache across day roll\n"
                    "        self._start_of_day_nav_paise",
                )
            ],
            cache_targets,
        ),
        (
            "H02_cache_corp_action_invalidation",
            GATE_PATH,
            gate_orig,
            [
                (
                    "        self._pre_report_cache.clear()\n"
                    "        reason = ReasonCode(event.event_kind)",
                    "        # mutant: stale cache across corporate action\n"
                    "        reason = ReasonCode(event.event_kind)",
                )
            ],
            cache_targets,
        ),
        (
            "H03_get_client_for_gate_bypass_token",
            LEDGER_PATH,
            ledger_orig,
            [(gate_tok_sig + "        self._verify_token(token)", gate_tok_sig + "        pass")],
            i10_targets,
        ),
    ]

    print("=== HARDENING MUTANTS (cache invalidation + gate token) ===", flush=True)
    h_killed = sum(1 for args in hard_mutants if apply_and_test(*args))
    print(f"Hardening Mutants Summary: {h_killed}/{len(hard_mutants)} killed", flush=True)

    assert GATE_PATH.read_bytes() == gate_orig
    assert EVAL_PATH.read_bytes() == eval_orig
    assert HEUR_PATH.read_bytes() == heur_orig
    assert LEDGER_PATH.read_bytes() == ledger_orig

    all_ok = (
        r_killed == len(r_mutants)
        and b_killed == len(b_mutants)
        and h_killed == len(hard_mutants)
    )
    return 0 if all_ok else 1


if __name__ == "__main__":
    raise SystemExit(main())
