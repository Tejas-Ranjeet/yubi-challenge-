# AI Assistance Audit Log (`AI_NOTES.md`)

Running log of mistakes, flawed assumptions, or subtle bugs encountered during development, how each was detected, and the technical fix applied.

---

## Entry 1 — Phase 0: R1 Restricted-Instrument Rule Self-Blocking Cure Sells
- **What went wrong:** The initial Phase 0 plan for rule `R1` (`I4`) prohibited *all* trades (`BUY` and `SELL`) on restricted/blacklisted instruments, which would have made newly restricted holdings unsellable and deadlocked `CureEngine` liquidations even in liquid markets.
- **How it was detected:** Caught during Phase 0 plan review before implementation by tracing the interaction between `R1` (`I4`), passive drift monitoring, and forced cure liquidations.
- **Technical diagnosis & fix:** Updated `R1` so it blocks `BUY` proposals on globally or client-restricted bonds (`RESTRICTED_INSTRUMENT`), while permitting `SELL` proposals on existing restricted holdings as violation-reducing cure trades (`APPROVED` / `APPROVED_CURE`). Encoded and verified via `test_I4_restricted_buy_blocked_and_sell_allowed_as_cure` and `test_adv_restricted_holding_sell_allowed_buy_blocked`.

## Entry 2 — Phase 2: Multi-Day Sector Credit Shock Repeatedly Applying Notch Downgrades
- **What went wrong:** In the initial Phase 2 `MarketSimulator.step_day()` + `RatingMigrationEngine.step_bond_rating()` implementation, `_active_shocks(day)` returned any `SECTOR_CREDIT_EVENT` over `[shock.day, shock.day + duration_days)`, and `step_bond_rating` applied `shock.downgrade_notches` on *every* day of the active window rather than only on `shock.day`. A 2-notch shock with `duration_days=5` would cascade 10 notches into `Rating.D`.
- **How it was detected:** Code inspection of `step_day()` against multi-day shock configurations during Phase 2 review.
- **Technical diagnosis & fix:** Passed `day` into `step_bond_rating()` and gated the deterministic notch jump strictly on `shock.day == day`, while keeping the elevated hazard multiplier active across `duration_days`.

## Entry 3 — Phase 2: Flat `AAA..A-` Default Hazard & Float RNG Path in Market Simulator
- **What went wrong:** (a) Initial `migration.py` computed default probability with `max(0, idx - 6)`, producing an identical `0.20%/yr` default probability across `AAA` through `A-` instead of strictly monotonic credit risk. (b) `simulator.py` and `migration.py` used `float` `rng.gauss()` / `rng.random()` before converting to `Decimal`.
- **How it was detected:** Reviewing matrix monotonicity invariants and verifying strict no-float paths prior to Phase 3.
- **Technical diagnosis & fix:** Replaced ad-hoc float probabilities with an explicit 14×14 `Decimal` `DAILY_TRANSITION_MATRIX` whose rows sum strictly to `1`, `D` is absorbing, and `p(D)` increases strictly monotonically from `AAA` (`0.0000004/day`) to `BB-` (`0.0002100/day`). Replaced float RNG draws in `simulator.py` and `migration.py` with integer-scaled `Decimal` draws (`_uniform_decimal` and 12-sample Irwin-Hall `_decimal_standard_normal`), eliminating all `float` operations from pricing, spreads, rates, and money paths.

## Entry 4 — Phase 1/3: Two Adversarial Test Fixture Arithmetic Errors
- **What went wrong:**
  1. `test_adv_price_crash_pushes_past_cap_zero_trades` initially started in breach (`ISS_B` at 80% against `max_issuer_weight_bps = 3000`), and an intermediate proposed fix crashed the same issuers (`ISS_A`/`ISS_B`) whose weights needed to rise — crashing a held bond shrinks numerator and NAV together, reducing its weight rather than pushing it over the cap.
  2. `test_adv_zero_cash_and_exact_limit_boundaries` reused bond `B1` (`daily_volume_limit=10`) for a 20-unit exact issuer-cap boundary check (`EX_OK`), causing liquidity rejection before reaching the 1-paisa issuer boundary.
- **How it was detected:** Running `tests/adversarial/` against the Phase 3 `ComplianceGate` and `DriftMonitor`.
- **Technical diagnosis & fix:** (1) Reconstructed the crash fixture with `ISS_A` at 28% (cap 30%), `ISS_B1` at 26%, `ISS_B2` at 26%, and 20% cash (`COMPLIANT` on day 1), crashing `B_B1` & `B_B2` by 50% on day 2 with zero day-2 trades so `ISS_A` passively reaches 37.84% (`CURE` flagged day 2, `deadline=3`, cured day 3). (2) Raised `B1.daily_volume_limit` to 100 for Parts 1–2, moved Part 3 liquidity test onto `B_LIQ` (`daily_volume_limit=10`), and added exact cash+fee and turnover inclusive boundary checks in Part 4.

## Entry 5 — Phase 4: Cross-Issuer/Sector Fee-Drag Breach When `pre_v == 0`
- **What went wrong:** In `ComplianceGate.process_proposal()`, `R5` checked only the traded bond's own `issuer_id` and `sector`, and `R6`'s `new_*_breach` check ran only when `pre_v > 0`. When `fee_bps = 5`, trading an unrelated bond shrank `NAV` by `fee_paise`, pushing a separate near-cap issuer/sector from `< cap` to `> cap` (`post_v > 0` from `pre_v == 0`). Also, `reconcile_client` re-scanned the full `AuditLog` every day (`O(T^2 * C)`).
- **How it was detected:** The independent `FractionBreachOracle` immediately flagged `seq=478` (`test_adv_multi_seed`) and `seq=698` (`test_adv_two_year`) with `post_v > 0 and not < pre_v=0`, while runtime profiling exposed `O(T^2)` log scanning.
- **Technical diagnosis & fix:** Extended `R4` and `R5` in `gate.py` to reject any trade that introduces a new issuer, sector, or sub-IG breach across *any* holding in the portfolio (even when `pre_v == 0` or on unrelated `SELL`s). Added per-client incremental audit checkpoints (`_ReconcileCursor`) in `Ledger.reconcile_client` and direct dataclass cloning (`clone_client_account`).

## Entry 6 — Phase 4: `elif` Bug Allowing IG `BUY` Fee Drag to Breach Sub-IG Cap
- **What went wrong:** In `ComplianceGate.process_proposal()` (`R4`), the `pre_v == 0 and post_report.sub_ig_breached` guard was placed in an `elif` branch after `if proposal.side == Side.BUY:`. Consequently, when an `AGGRESSIVE` client sat at `14.9998%` sub-IG exposure (`< 15%`), `BUY`ing an *investment-grade* bond (`bond.rating not in sub_ig_ratings`) incurred a `fee_paise` drag that shrunk `NAV`, pushing the existing `BB` holding to `15.000189%` while bypassing `elif`.
- **How it was detected:** Running the full 50-client × 504-day simulation through `FractionBreachOracle`, which flagged 6 trades (starting at `seq=12095`, `DUR_41_CLIENT_008_0`, `post_v=3227/1704527220`).
- **Technical diagnosis & fix:** Changed `elif pre_v == Decimal("0") and post_report.sub_ig_breached:` to an unconditional `if` inside `R4`, catching fee-drag sub-IG breaches regardless of trade side or rating.

## Entry 7 — Phase 4/5: Premature `UNRESOLVABLE_BREACH` Escalation Before Deadline-Day Cure
- **What went wrong:** In `Orchestrator.run()`, `DriftMonitor.assess_day()` ran *before* `CureEngine` on day `t+1` with deadline escalation enabled, causing clients flagged on day `t` (`cure_deadline_day = t + 1`) to be escalated to `UNRESOLVABLE_BREACH` (`buy_frozen = True`) before `CureEngine` had executed on day `t+1`.
- **How it was detected:** Inspecting passive vs unresolvable breach counts (`unresolvable=86`) on the 50-client × 504-day diagnostic pass.
- **Technical diagnosis & fix:** Added `allow_deadline_escalation: bool = True` to `DriftMonitor.assess_day()`, passing `False` on the pre-cure morning assessment and `True` on the post-cure assessment so `CureEngine` gets its full deadline day (`t+1`) before `UNRESOLVABLE_BREACH` triggers.

## Entry 8 — Phase 5: Runtime Regression (`~22s` -> `53s` Gated / `114.8s` Combined) & Hotpath Waste
- **What went wrong:** Combined `make run` grew to `114.78s` (`53.242s` gated + `59.025s` baseline under earlier load; `36.149s` clean gated) compared to early Phase 4 (~`22s`).
- **How it was detected:** `cProfile` and isolated oracle/no-oracle timing on `seed=42`, `attacks=2`. Three structural bottlenecks were isolated: (1) `evaluate_client_compliance()` scanned `client.positions` twice (`compute_nav_paise` + `sorted(positions)`), acquired `localcontext()`, and performed unconditional `Decimal(val) / Decimal(nav)` divisions across `147,774` calls even when compliant; (2) `FractionBreachOracle.compute_violation_fraction()` eagerly allocated `1.46M` `Fraction` objects before checking integer cross-multiplied caps; (3) `Orchestrator.run()` called `gate.get_client_view()` unconditionally after every proposer (`126,000` clones), even on zero-approval passes or after the final proposer; and `cli._run_cmd` executed full 504-day gated and baseline runs sequentially.
- **Technical diagnosis & fix:** Converted `evaluate_client_compliance()` and `compute_violation_fraction()` to single-pass integer cross-multiplication pre-checks (computing `Decimal`/`Fraction` only on non-compliant items), skipped `get_client_view()` refreshes unless a proposer achieved `APPROVE` with another proposer remaining, and scoped `make run` to the full 2-year single-process gated run (`29.721s` simulation runtime, `p50=37.30us`, `21,075.7 dec/s`, byte-identical `audit_head` and `ledger_hash`), leaving the parallel 5-seed gated-vs-baseline comparison in `make bench`.

## Entry 9 — Phase 5: Granular Short-Sell Mutant `R2b` Exposes Zero-Only Coverage in `test_I5`
- **What went wrong:** During the final granular `R0–R6` mutation sweep (`run_mutants.py`), mutating only `held.quantity < proposal.quantity` to `False` (while leaving `held is None` active) in `ComplianceGate.process_proposal()` survived `tests/invariants/` and `test_rule_priority_and_reason_codes.py`.
- **How it was detected:** Reviewing the per-mutant survival report (`9/10` rule mutants killed; `R2b_short_selling` survived). `test_I5_cash_never_negative_no_leverage_no_short_selling` previously tested selling an unheld bond (`held is None`), not overselling a partial holding (`held.quantity = 1`, `SELL quantity = 2`).
- **Technical diagnosis & fix:** Added a partial-holding oversell assertion (`C2` holding `1` unit attempting `SELL 2`, expecting `REJECT` + `ReasonCode.INSUFFICIENT_HOLDINGS` and `quantity == 1` preserved) to [test_I5_cash_no_leverage_no_short.py](tests/invariants/test_I5_cash_no_leverage_no_short.py).

## Entry 10 — Upgrades: Missing Annotations/Imports Caught During Refactoring
- **What went wrong:** (a) Initial upgrade checks used `build_bond_view` (non-existent), positional arguments on keyword-only `make_proposal`, and `MarketStepResult.rating_events`; (b) adding `precomputed_market` type hints to `Orchestrator` omitted `Mapping` from `collections.abc`.
- **How it was detected:** Immediately caught by `pytest` collection (`test_group1_upgrades.py`), `ruff`, and `mypy --strict`.
- **Technical diagnosis & fix:** Switched to `build_market_view`, keyword-only `make_proposal(...)`, direct `Bond.status`/`Bond.rating` inspection in `MarketSimulator`, and added `Mapping` to [orchestrator.py](src/engine/orchestrator.py).

## Entry 11 — Group 3 Mutation Sweep: `B14` Survived Due to 6-Paisa vs 1-Paisa Gap
- **What went wrong:** During the final Group 3 mutation check, adding `B14_lowest_bucket_allow_1_over` (`(lowest_bucket_paise - 1) * BPS_DENOMINATOR > cap * nav`) initially survived `test_lowest_bucket_cap_inclusive_boundary_and_fee_drag` because its reject fixtures sat 6 paise (`20,000` vs `19,994`) and 100 paise (`300` vs `200`) above the `200 bps` cap rather than `1` paisa above.
- **How it was detected:** Reviewing the per-mutant log (`Boundary Mutants Summary: 13/14 killed; [SURVIVED] B14_lowest_bucket_allow_1_over`).
- **Technical diagnosis & fix:** Added an exact 1-paisa inclusive vs 1-paisa-over check (`200` paise approved vs `201` paise rejected on `10,000` NAV) to [test_group1_upgrades.py](tests/unit/test_group1_upgrades.py), killing `14/14` boundary mutants.

## Entry 12 — Final Hardening: `test_report_and_cli.py` Overwriting `reports/` & Cache Fixture Concentration
- **What went wrong:** (a) `test_cli_run_and_bench_entrypoints` in `tests/unit/test_report_and_cli.py` called `main(["run", "--config", ..., "--attacks", "1"])` without `--audit-out` or `--html-out`, silently overwriting `reports/last_run_audit.json` and `reports/report.html` during `pytest` runs (`verify-audit` subsequently checked an 86-entry test bundle instead of the 76,805-proposal `make run` output). (b) In `test_cache_pre_report_invalidated_on_corporate_action_and_day_roll`, Part 1 (`B_SRC=69%`) and Part 2 (`B_SRC=52%`) exceeded the `30%` issuer cap (`0.40` / `0.22` initial violation instead of `0.01` / `0`).
- **How it was detected:** (a) Running `cli.py verify-audit` after `pytest` printed `checked=86 entries`; (b) `pytest` caught `AssertionError: Decimal('0.40') == Decimal('0.01')`, `Decimal('0.22') == Decimal('0')`, and `Sector.IT`.
- **Technical diagnosis & fix:** Routed `test_cli_run_and_bench_entrypoints` artifacts to `tmp_path` (`--audit-out`/`--html-out`), added `test_cli_tests_leave_reports_dir_untouched` to enforce zero side effects on `reports/`, and split fixture holdings under `30%` (`B_SRC=28% + cash=41%` for Part 1; `B_SRC1=26% + B_SRC2=26% + cash=20%` for Part 2).


