**Submission Header:** Problem 5 – Autonomous Portfolio Management System  
**Candidate Name:** Tejas Ranjeet  
**Institution & Roll Identifier:** VIT Bhopal University | 23BCE10419  
**GitHub Repository Link:** https://github.com/Tejas-Ranjeet/yubi-challenge-  
**Target Commit Hash:** see submission message

## 1. Problem Definition
Multi-agent fixed-income management across 50 accounts over 504 trading days pits return-seeking and adversarial agents against rate shocks, downgrades, defaults, and liquidity freezes. **"Zero breaches"** means **zero gate-allowed breaches**: zero `APPROVED` trades creating a violation (`pre_v=0, post_v>0`), failing to shrink an active violation (`post_v>=pre_v>0`), or breaking cash, short, restriction, freeze, liquidity, or turnover limits.

## 2. Solution Approach with Usecase
Daily orchestration separates untrusted proposers from deterministic custody:
1. **Market Step:** Reprice 50 INR bonds via Vasicek base rates (`50 bps` floor), spreads, transitions, shocks, coupons, and maturities.
2. **Drift Assessment:** `DriftMonitor` flags compliant accounts out of limits (`COMPLIANT->CURE`, next-day deadline) without early escalation.
3. **Cure Engine:** Emits violation-reducing sells ranked by lowest `liquidity_cost_bps`.
4. **Escalation & Proposals:** Uncured deadline breaches freeze buys (`UNRESOLVABLE_BREACH`); `YieldSeeking`, `DurationTargeting`, `Rebalance`, and `AdversarialProposer` act on frozen views through `ComplianceGate`.
5. **Sizing & Cap Trade-offs:** A `5%` soft-limit buffer cuts intraday flags (`4,162->124`), not EOD breach client-days (`707->811`), lowering return (`13.15%->11.74%`). Liquidity-aware sizing (`N=3`) lowers `seed 42` cure mean (`6.35->5.15d`, `unres 77->75`), while a `200 bps` `{BB, BB-}` cap lifts `seed 303` return (`7.82%->8.71%`).

## 3. User Interface Design wherever applicable
CLI subcommands (`make run`, `make bench`, `make stress`, `verify-audit`, `explain <proposal_id>`) report `rf=0.0%`, rule traces, and metrics; `make run` emits deterministic, offline, light/dark `reports/report.html` (inline SVG charts: NAV, breaches, cure histogram, gated vs baseline).

## 4. System Architecture & Technical Approach
Proposers lack `Ledger` access; writes require `ComplianceGate`'s private `_GateWriteToken`. Compliance computes `w = value/NAV; V = sum over issuers max(0, w-cap) + sum over sectors max(0, w-cap) + max(0, w_subIG-cap) + weights of disallowed/restricted holdings` (+ lowest-bucket excess), cross-checked post-run by `FractionBreachOracle`. Integer paise avoids rounding drift in cash, fees (`(notional*fee_bps+5000)//10000`), and cross-multiplied caps; 28-digit `Decimal` prices DCF cleanly; SHA-256 canonical-JSON chains support `verify-audit`.

## 5. Invariants, Concurrency & Edge Conditions
Invariants I1–I13 enforce concentration, rating, restriction, cash, short, liquidity, turnover, isolation, determinism, conservation, and audit chaining. `ComplianceGate` is **single-threaded and sequential** (`ProcessPoolExecutor` parallelizes `make bench`/`make stress`). Eighty-one tests (`Hypothesis` `derandomize=True`, `examples/*.csv` end-to-end) cover `NaN`/missing prices, defaulted/matured bonds, tampered audits, split orders, 1-paisa boundaries, and 50%-crash drift, killing `12/12` rule/upgrade and `14/14` boundary mutants.

## 6. Empirical Benchmarks & Performance Metrics
Windows AMD64, Python 3.12.15, 16 logical (12 physical) cores, `configs/default.json` (`50` clients, `50` bonds, `504d`, `5 bps` fee, `5%` buffer, `N=3`, lowest-bucket `200 bps`, `rf=0.0%`), `0` oracle disagreements. Synthetic seeded data; stylized, **not calibrated to S&P**. CI Docker (`--network=none`): `11s` build, `16s` `make run` (`p50=2.11us`, `104,144.9 dec/s`), byte-identical hashes vs Windows.
- **Single-process (`make run`, `seed=42`, `attacks=2`):** `28.957s` gated + `18.659s` baseline (`53.419s` wall; `51.705s` `%TEMP%`); `76,805` proposals (`11,448` approved); `0` breaches; `p50=8.20us`, `p95=106.60us`, `p99=186.40us`, gate-only `30,665.6 dec/s` (E2E `2,652.4`); `133` episodes / `821` client-days, `80` unresolvable; return `11.7107%`, Sharpe `1.5456` (Baseline: `12,720` breaches). Flags OFF matches `audit_head=035ff0ed0cc40c25...`, `ledger_hash=6bfebde5789560de...`.
- **20-seed `make bench` (`attacks=2`, `16` workers, `177.044s`):**
  - **Gated:** `0` breaches; `122.05±50.35` episodes; `1,481.05±2,058.49` EOD client-days (`CI95=[517.65..2,444.46]`); `45.10±20.86` unresolvable (`CI95=[35.34..54.86]`); `p50=9.51us`, `p95=102.32us`, `p99=2,568.32us`; return `11.68±1.57%` (`CI95=[10.94..12.41]%`), Sharpe `1.58±0.25` (`CI95=[1.46..1.69]`).
  - **Baseline (`R1–R6` off):** `13,107.50±1,251.90` breaches; return `14.20±1.89%` (`CI95=[13.32..15.08]%`), Sharpe `1.72±0.24` (`CI95=[1.61..1.84]`). Higher baseline return **likely reflects** uncapped illiquid/sub-IG carry; overlapping Sharpe CIs indicate no significant Sharpe difference.
- **Stress (`make stress`):** `0` gate breaches across `rate_plus_300bps`, `sector_default_cluster`, `multi_bond_liquidity_freeze`, and `downgrade_wave`.

## 7. Trade-Off Analysis & Scalability Limits
- **Limitation:** Unresolvable breaches (`45.10/run`: `INSUFFICIENT_LIQUIDITY`, `DEFAULTED_HOLDING`) freeze buys because the bond cannot be sold (no market after default, or volume limit reached). On `seed 303`, `INDBOND_012` defaulted on day `45` across `10` holders (`4,590` defaulted client-days at `200 bps`, return `7.82%->8.71%`; `0 bps` removes holders -> `0` defaulted days, `9.02%` return).
- **10x Scale:** Projected (linear extrapolation, not measured): ~`290s` from ~`29s`, bottlenecked at `evaluate_client_compliance`, `FractionBreachOracle`, `clone_client_account` / `get_client_view`, and `price_bond`. Fix: incremental `Ledger` exposures and `client_id` sharding (coordinated volume caps).

## 8. AI Assistance Audit Log (Mandatory)
Antigravity ran **Gemini 4 Hydrogen (XHigh)**. Claude and ChatGPT were used for problem selection, prompt design and phase reviews; Antigravity wrote the code. Documented flaws ([AI_NOTES.md](AI_NOTES.md)):
1. **R1 self-blocking cure sells (Entry 1):** Symptom: Phase 0 design blocked restricted `SELL`s with `BUY`s. Diagnosis: newly restricted holdings became unsellable, deadlocking cures. Fix: block `BUY`s only; allow cure `SELL`s.
2. **Crash fixture errors (Entry 4):** Symptom/Diagnosis: initial test started in breach (`ISS_B 80%>30%`), and proposed fix crashed held issuers (shrinking weights with NAV). Fix: crash **other** holdings `50%` (`ISS_A 28%->37.84%`).
3. **Fee-drag `elif` loophole (Entry 6):** Symptom: `FractionBreachOracle` caught `6` sub-IG breaches (`seq=12095`). Diagnosis: `R4`'s `pre_v==0` guard sat in `elif` after `Side.BUY`, bypassed when IG buys shrank NAV. Fix: unconditional `if`.
