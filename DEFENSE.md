# Technical Defense Reference (`DEFENSE.md`)

> Supplemental technical defense guide, invariant-to-mutant traceability matrix, empirical answers, and modified-constraints cookbook.

---

## 1. Architecture Walk-Through
The core architectural invariant is **structural write isolation (`I10`)**:
1. **`MarketSimulator` (`src/market/simulator.py`, `rates.py`, `migration.py`, `pricing.py`)**: Advances synthetic trading days (`0..503`) using integer/28-digit `Decimal` math (zero floats), Vasicek short rates (`50 bps` floor), credit spreads, `14x14` rating transitions, scheduled shocks, DCF dirty/clean/accrued pricing, and coupon/maturity corporate actions.
2. **`DriftMonitor` (`src/compliance/drift.py`)**: Checks daily MTM positions. Compliant accounts breaching limits transition `COMPLIANT -> CURE` with `cure_deadline_day = day + 1`. Pre-cure runs use `allow_deadline_escalation=False`; post-cure runs allow escalation to `UNRESOLVABLE_BREACH` (`buy_frozen=True`) once the full deadline day expires uncured.
3. **`CureEngine` (`src/compliance/cure.py`)**: Ranks offending holdings deterministically by `(liquidity_cost_bps, bond_id)` and constructs smallest violation-reducing `SELL` proposals respecting remaining bond volume and turnover headroom.
4. **Proposers (`src/agents/`)**: Heuristic (`YieldSeekingProposer`, `DurationTargetingProposer`, `RebalanceProposer`) and adversarial (`AdversarialProposer`) agents receive immutable `ClientReadOnlyView` / `MarketReadOnlyView` snapshots (`MappingProxyType`, `frozen=True` dataclasses). They hold zero references to `Ledger`, `ComplianceGate`, or `_GateWriteToken`.
5. **`ComplianceGate` (`src/compliance/gate.py`)**: Sole holder of `_GateWriteToken`. Evaluates `R0 -> R6` sequentially using cross-multiplied integer paise boundaries and `Decimal` violation magnitude `V`, records one `DecisionRecord`, appends one canonical-JSON SHA-256 `AuditEntry`, and executes approved settlements on `Ledger`.
6. **`FractionBreachOracle` (`src/compliance/oracle.py`)**: Replays initial client accounts plus `AuditLog` entries post-run using `fractions.Fraction` exact rational arithmetic and checks `gate_allowed_breaches == 0` and `classification_disagreements == 0`.

---

## 2. Compliance Rule Catalog, Invariants & Guarding Mutants

| Rule | Business Rationale | Invariant(s) | Guarding Tests & Killed Mutants (`scripts/run_mutants.py`) |
| :--- | :--- | :--- | :--- |
| **R0: Integrity** | Reject unknown client/bond, `quantity <= 0`, matured, defaulted (`D`), or non-finite/non-positive prices before financial evaluation. Structural ledger law. | `I7` | `test_rule_priority_and_reason_codes`, `test_market_simulator.py` / `R0_integrity_guards` |
| **R1: Restricted Policy** | Block `BUY`s on globally or client-blacklisted bonds while allowing `SELL`s on existing restricted holdings so compliance can cure exits. | `I4` | `test_I4_restricted_instruments.py`, `test_adv_restricted_holding_sell_allowed_buy_blocked` / `R1_restricted_buys` |
| **R2: Cash & Short-Sale** | Enforce `cash_paise >= notional + fee` on buys (zero margin/leverage) and `held.quantity >= quantity` on sells (zero short-selling). Structural ledger law. | `I5`, `I12` | `test_I5_cash_no_leverage_no_short.py`, `test_adv_exact_cap_boundaries_inclusive` / `R2a_cash_sufficiency`, `R2b_short_selling`, `B11`, `B12` |
| **R3: Liquidity & Turnover** | Cap cumulative daily volume per bond (`daily_volume_limit`) and daily traded notional vs start-of-day NAV (`daily_turnover_cap_bps`) via inclusive integer cross-multiplication. | `I6` | `test_I6_liquidity_and_turnover.py`, `test_adv_exact_cap_boundaries_inclusive` / `R3a_instrument_liquidity`, `R3b_turnover_cap`, `B07`–`B10` |
| **R4: Rating, Sub-IG & Lowest Bucket** | Restrict buys to risk-profile rating tiers, enforce `AGGRESSIVE` sub-IG cap (`1500 bps`), enforce optional lowest-bucket `{BB, BB-}` cap (`200 bps`), and prevent fee-drag NAV shrink from tipping compliant holdings over cap. | `I3` | `test_I3_rating_eligibility.py`, `test_group1_upgrades.py`, `test_rule_priority_and_reason_codes` / `R4_rating_and_sub_ig`, `R4_lowest_bucket_cap`, `B05`, `B06`, `B13`, `B14` |
| **R5: Issuer & Sector Concentration** | Enforce single-issuer (`2000 bps` default) and sector (`4000 bps` default) diversification caps across all holdings, blocking buys and cross-holding fee-drag breaches. | `I1`, `I2` | `test_I1_issuer_cap.py`, `test_I2_sector_cap.py`, `test_adv_exact_cap_boundaries_inclusive` / `R5_issuer_sector_concentration`, `B01`–`B04` |
| **R6: Cure & Buy-Freeze Policy** | Freeze `BUY` orders for `UNRESOLVABLE_BREACH` (`buy_frozen=True`) and require any trade during active breach (`pre_v > 0`) to introduce zero new breaches (`INTRODUCES_NEW_BREACH`) and strictly reduce `V` (`post_v < pre_v`). | `I8`, `I9` | `test_I8_drift_and_cure_policy.py`, `test_I9_non_compliant_reducing_only.py` / `R6a_buy_frozen`, `R6b_cure_reducing_only` |

Additional hardening mutants: `H01_cache_day_roll_invalidation`, `H02_cache_corp_action_invalidation`, `H03_get_client_for_gate_bypass_token`. All **29 / 29 mutants** are killed.

---

## 3. Model Answers for Live Defense

1. **Why are `SELL`s of restricted holdings allowed (`R1` buy-only)?**
   If `R1` blocked both `BUY` and `SELL`, any newly restricted bond already held in client inventory would be permanently trapped: `CureEngine` could never liquidate it, forcing immediate `UNRESOLVABLE_BREACH` deadlock even in liquid markets. Blocking `BUY` only stops new exposure while enabling compliant exit via `SELL` (`APPROVED_CURE`).

2. **What is a gate-allowed breach and why is the oracle independent?**
   A gate-allowed breach is an `APPROVED` trade whose exact post-trade violation `V_post > 0` is not strictly less than `V_pre` (including `0 -> >0` fee-drag breaches), or that violates structural `R1`–`R6`/cash/short/cap rules. `FractionBreachOracle` (`src/compliance/oracle.py`) replays only initial client balances plus immutable `AuditLog` records using Python's exact rational `fractions.Fraction` type (completely separate code path from `ComplianceGate`'s `Decimal` evaluator), catching even 1-paisa cross-holding rounding/control-flow defects (such as the Phase 4 `elif` bug in `AI_NOTES.md` Entry 6).

3. **Why do unresolvable breaches remain, and why did combined upgrades not improve `seed 42`?**
   Unresolvable breaches remain when market constraints physically prevent risk-reducing liquidation before `cure_deadline_day` (`INSUFFICIENT_LIQUIDITY` when `remaining_daily_volume == 0`, `DEFAULTED_HOLDING` when rating hits `D`, or `TURNOVER_CAP_EXHAUSTED` when `cure_exempt_from_turnover_cap=False`). For example, in single-seed case study `seed 303`, `INDBOND_012` defaults on day `45` across `10` holders (`4,590` defaulted client-days).
   On **`seed 42` (`attacks=2`)**, enabling both combined upgrades (`liquidity_sizing_days=3` + `200 bps` `{BB, BB-}` cap) was **not an improvement**: it recorded **`133` passive episodes, `821` EOD client-days, `80` unresolvable breaches, `11.7107%` return, and `1.5456` Sharpe**, vs **`124` episodes, `811` EOD client-days, `77` unresolvable, `11.7433%` return, and `1.5574` Sharpe** with those two flags OFF. Limiting `N=3` exit horizon and `{BB, BB-}` weight forces broader diversification into other bonds whose downgrades/concentration drift triggered slightly more cure/liquidity contention on `seed 42`, whereas `seed 303` benefited from capping `{BB, BB-}` carry before `INDBOND_012` defaulted (`7.82% -> 8.70%` at `attacks=2`; `7.82% -> 8.71%` at `attacks=7`).

4. **Why is `cache_pre_report` never stale?**
   `ComplianceGate` caches each client's latest `ViolationReport` only when `cache_pre_report=True`, clearing or updating at every possible state-mutation point: `self._pre_report_cache.clear()` in `begin_trading_day()` (prices/statuses changed), `self._pre_report_cache.clear()` in `apply_corporate_action()` (cash/positions changed), `self._pre_report_cache.pop(client_id, None)` in `set_client_compliance_state()`, and `self._pre_report_cache[cid] = post_report` immediately after `APPROVE` in `process_proposal()`. Guarded by multi-day `cache_pre_report=True == False` hash parity tests and `H01`/`H02` invalidation mutants.

5. **How does `I10` hold with `get_client_for_gate`?**
   `Ledger.get_client_for_gate(client_id, token)` calls `self._verify_token(token)` (`UnauthorizedLedgerWriteError` on mismatch) so no caller without `ComplianceGate`'s private `_GateWriteToken` can invoke it. Agents and monitors (`ClientReadOnlyView`, `MarketReadOnlyView`, `src/agents/`) receive frozen dataclasses + `MappingProxyType` views and have zero AST/runtime references to `Ledger`, `get_client_for_gate`, or `_GateWriteToken` (verified by `test_I10` + mutant `H03`). Read-only callers and reports continue using `get_client_readonly_copy()`.

6. **How was the `tests-overwrote-reports` defect found and fixed?**
   After running `pytest`, invoking `python -m src.report.cli verify-audit` checked `reports/last_run_audit.json` and printed `checked=86 entries` instead of the `76,805`-entry `make run` bundle. Investigation (`git grep "main(" tests/`) showed `test_cli_run_and_bench_entrypoints` in `tests/unit/test_report_and_cli.py` called `main(["run", ...])` without `--audit-out` or `--html-out`. Fixed by routing test outputs into pytest `tmp_path` and adding `test_cli_tests_leave_reports_dir_untouched` to fail if `reports/` is ever modified during tests.

7. **How does the system scale to `10x`, based on the measured `C2` curve?**
   Measured single-process scaling sweep (`scripts/scale_sweep.py`, `504` days, `seed=42`, `attacks=2`):
   - `25x25`: `48,167` proposals in `28.509s`
   - `50x50`: `76,805` proposals in `52.584s` (`1.84x`)
   - `100x100`: `131,537` proposals in `77.421s` (`1.47x`)
   - `200x200`: `333,564` proposals in `173.444s` (`2.24x`)
   Fitting $T(C) = 1.8940 \cdot C^{0.837}$ gives **`344.5s` at `10x` (`C=500`, `500` clients × `500` bonds, projected from a fitted curve, not measured)** on Windows. Sub-linear amortization holds through `100x100`, after which proposal volume jumps `2.54x` (`131k -> 333k`) and drives super-doubling (`2.24x`) step growth. Scaling cleanly requires: (a) maintaining incremental issuer/sector/bucket exposure totals in `Ledger` (eliminating `O(holdings)` position scans in `evaluate_client_compliance` and `compute_violation_fraction`), and (b) partitioning proposers/ledger evaluation by `client_id` shards coordinated through a central atomic bond-volume allocator (`I6` `daily_volume_limit`).

---

## 4. Known & Deliberately Unchanged `src/` Implementation Notes

To keep `src/` strictly frozen (`0` diffs against `submit-fallback`) and preserve default hashes (`103e4d4926260723...` / `9a76cdbabad2c0f8...`), three non-critical items in `src/` are documented here as known and deliberately left unchanged:
1. **`SimulationConfig.from_json` (`src/engine/config.py`)**: Does not deserialize `enable_r1_restricted`, `enable_r3_liquidity_turnover`, `enable_r4_rating`, `enable_r5_concentration`, or `enable_r6_cure_freeze` from JSON `rule_set` blocks (those booleans default to `True` in `RuleSetConfig`; rule-disabling tests and `make demo-live` modify `RuleSetConfig` directly instead).
2. **`compute_violation_magnitude` (`src/compliance/evaluator.py`)**: Unused thin wrapper over `evaluate_client_compliance(...).total_violation_magnitude` kept intact to preserve zero `src/` edits.
3. **Baseline latency & throughput reporting**: Reported separately from gated runs by **`make perf`** (`scripts/perf.py`), not printed inside `cli run` (`make run`) or `cli bench` (`make bench`).

---

## 5. Modified-Constraints Cookbook

| Constraint Change | Exact Files & Symbols to Update | Tests & Mutants Affected |
| :--- | :--- | :--- |
| **Add a new compliance rule (e.g. `R7`)** | 1. Toggle/limit fields in `src/compliance/rules.py` (`RuleSetConfig`) & `src/engine/config.py` (`SimulationConfig.from_json`)<br>2. Breach flags/reasons in `src/domain/models.py` (`ReasonCode`, `ViolationReport`)<br>3. Scalar penalty in `src/compliance/evaluator.py` & `src/compliance/oracle.py`<br>4. Enforcement in `src/compliance/gate.py` (`ComplianceGate.process_proposal`), plus `cure.py` & `drift.py`<br>5. Rule label/explanation in `src/report/diagnostics.py` (`_RULE_CHAIN`, `_REASON_EXPLANATIONS`) | New invariant test in `tests/invariants/` + boundary test + rule-disable mutant in `scripts/run_mutants.py`. |
| **Change a rating bucket** | `RuleSetConfig.profile_allowed_ratings`, `sub_ig_ratings`, or `lowest_bucket_ratings` in `src/compliance/rules.py`, plus `configs/default.json` overrides (`enable_lowest_bucket_cap`, `max_lowest_bucket_weight_bps`). | `tests/invariants/test_I3_rating_eligibility.py`, `tests/unit/test_rule_priority_and_reason_codes.py`, `tests/unit/test_group1_upgrades.py`. |
| **Change the rebalance / cure deadline** | `RuleSetConfig.cure_deadline_offset_days` in `src/compliance/rules.py` and `configs/default.json` (`rule_set.cure_deadline_offset_days`); assessed in `DriftMonitor.assess_day` (`src/compliance/drift.py`). | `tests/invariants/test_I8_drift_and_cure_policy.py`, `tests/adversarial/test_adversarial_scenarios.py` (crash test expects next-day deadline when offset=`1`). |
| **Change transaction fees (`fee_bps`)** | `RuleSetConfig.fee_bps` in `src/compliance/rules.py` and `configs/default.json` (`rule_set.fee_bps`); computed via integer half-up `(notional * fee_bps + 5000) // 10_000` in `compute_fee_paise` (`src/domain/money.py`). | `tests/invariants/test_I12_conservation.py`, `tests/unit/test_money_and_hashing.py`, `tests/adversarial/test_adversarial_scenarios.py` (`cash_plus_fee` boundary), `B11`/`B12` mutants. |
