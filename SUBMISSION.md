**Submission Header:** Problem 5 – Autonomous Portfolio Management System  
**Candidate Name:** Tejas Ranjeet  
**Institution & Roll Identifier:** VIT Bhopal University | 23BCE10419  
**GitHub Repository Link:** https://github.com/Tejas-Ranjeet/yubi-challenge-  
**Target Commit Hash:** see submission message

## 1. Problem Definition
Multi-agent management across 50 INR bond accounts over 504 days pits return-seeking and adversarial agents against shocks, downgrades, defaults, and freezes. **"Zero breaches"** means **zero gate-allowed breaches**: zero `APPROVED` trades creating violations (`pre_v=0, post_v>0`), non-reducing cures (`post_v>=pre_v>0`), or cash, short, restriction, freeze, liquidity, or turnover breaches.

## 2. Solution Approach with Usecase
Daily orchestration separates untrusted proposers from deterministic custody:
1. **Market:** Reprice 50 bonds under Vasicek rates (`50 bps` floor), spreads, migrations, shocks, coupons, maturities.
2. **Drift:** `DriftMonitor` flags limit breaches (`COMPLIANT->CURE`, next-day deadline) without early escalation.
3. **Cure:** Emits violation-reducing sells by lowest `liquidity_cost_bps`.
4. **Proposals:** Uncured breaches freeze buys (`UNRESOLVABLE_BREACH`); `YieldSeeking`, `DurationTargeting`, `Rebalance`, `AdversarialProposer` act via frozen views on `ComplianceGate`.
5. **Ablations & Combined Effect:** Single-change ablations: `5%` buffer cuts intraday flags (`4,162->124`), not EOD days (`707->811`), return (`13.15%->11.74%`); `N=3` lowers `seed 42` cure mean (`6.35->5.15d`, `unres 77->75`); `200 bps` `{BB, BB-}` cap (single-seed `seed 303` case study) lifts return (`7.82%->8.70%` `attacks=2`; `8.71%` `attacks=7`). Combined defaults (`seed 42`) yield `133` episodes, `821` client-days, `80` unresolvable, `11.7107%` return, `1.5456` Sharpe vs earlier `124/811/77`, `11.7433%`, `1.5574`—plainly not an improvement on `seed 42`.

## 3. User Interface Design wherever applicable
CLI (`run`, `bench`, `stress`, `verify-audit`, `explain <id>`) outputs `rf=0.0%`, rule traces, and metrics; `run` writes offline light/dark `reports/report.html` (inline SVG charts).

## 4. System Architecture & Technical Approach
Proposers lack `Ledger` write access; mutations need `ComplianceGate`'s `_GateWriteToken`. Gate computes `w = value/NAV; V = sum over issuers max(0, w-cap) + sum over sectors max(0, w-cap) + max(0, w_subIG-cap) + weights of disallowed/restricted holdings` (+ lowest-bucket excess), checked post-run by `FractionBreachOracle`. Integer paise avoids cash, fee (`(notional*fee_bps+5000)//10000`), and cap rounding drift; 28-digit `Decimal` prices DCF; SHA-256 canonical JSON chains enable `verify-audit`.

## 5. Invariants, Concurrency & Edge Conditions
Invariants I1–I13 enforce concentration, rating, restriction, cash, short, liquidity, turnover, isolation, determinism, conservation, and hash chaining. `ComplianceGate` is **sequential** (`ProcessPoolExecutor` shards `bench`/`stress`). Eighty-one tests (`Hypothesis` `derandomize=True`, `examples/*.csv`) cover `NaN`/missing prices, defaults/maturities, tampered audits, split orders, 1-paisa bounds, and 50%-crash drift, killing `12/12` rule/upgrade and `14/14` boundary mutants.

## 6. Empirical Benchmarks & Performance Metrics
Windows AMD64, Python 3.12.15, 16 logical (12 physical) cores, `configs/default.json` (`50` clients/bonds, `504d`, `5 bps` fee, `5%` buffer, `N=3`, lowest-bucket `200 bps`, `rf=0.0%`), `0` oracle disagreements. Synthetic seeded stylized data (**not calibrated to S&P**). Timings vary between runs.
- **CI Docker `make run` (`--network=none`, `seed=42`, `attacks=2`):** `16–26s`: run `47360176340` (`1b5f78b`: `11s` build, `16s` run, `p50=2.11us`, `104,144.9 dec/s`) and run `47361661161` (`4c13a9e`: `10s` build, `26s` run, `13.637s` gated, `p50=3.47us`, `p95=51.78us`, `p99=64.06us`, `62,910.1 dec/s`), byte-identical hashes vs Windows.
- **Windows single-process `python -m src.report.cli run` (`seed=42`, `attacks=2`):** `53–77s` wall (`91e0851` tree pre-commit `53.419s`, `p50=8.20us`, `p95=106.60us`, `p99=186.40us`; `4c13a9e` clone `76.747s`, `p50=12.40us`, `p95=170.00us`, `p99=227.90us`); `76,805` proposals (`11,448` approved); `0` breaches; `133` episodes / `821` client-days, `80` unresolvable; `11.7107%` return, `1.5456` Sharpe (Baseline: `12,720` breaches). Flags OFF matches `035ff0ed0cc40c25...`/`6bfebde5789560de...`.
- **20-seed parallel `bench` (`attacks=2`, `16` workers, `177–349s`, `91e0851`/`4c13a9e`):**
  - **Gated:** `0` breaches; `122.05±50.35` episodes; `1,481.05±2,058.49` EOD client-days (`CI95=[517.65..2,444.46]`); `45.10±20.86` unresolvable (`CI95=[35.34..54.86]`); multi-worker contention `p99=2,568.32–4,116.78us`; return `11.68±1.57%` (`CI95=[10.94..12.41]%`), Sharpe `1.58±0.25` (`CI95=[1.46..1.69]`).
  - **Baseline (`R1–R6` off):** `13,107.50±1,251.90` breaches; return `14.20±1.89%` (`CI95=[13.32..15.08]%`), Sharpe `1.72±0.24` (`CI95=[1.61..1.84]`). Higher baseline return **likely reflects** uncapped illiquid/sub-IG carry; overlapping Sharpe CIs show no significant gap.
- **Stress (`seed=42`):** `0` gate breaches across `rate_plus_300bps`, `sector_default_cluster`, `multi_bond_liquidity_freeze`, `downgrade_wave`.

## 7. Trade-Off Analysis & Scalability Limits
- **Limitation:** Unresolvable breaches (`45.10/run`: `INSUFFICIENT_LIQUIDITY`, `DEFAULTED_HOLDING`) freeze buys because the bond cannot be sold (no market after default, or volume limit reached). Single-seed `seed 303` case study: `INDBOND_012` defaulted day `45` across `10` holders (`4,590` defaulted days, return `7.82%->8.70%` `attacks=2`; `8.71%` `attacks=7`).
- **10x Scale:** Projected (linear extrapolation from CI `13.637s` gated run `47361661161`, not measured): ~`136s`, bottlenecked at `evaluate_client_compliance`, `FractionBreachOracle`, `clone_client_account`/`get_client_view`, `price_bond`. Fix: incremental `Ledger` exposures and `client_id` sharding (coordinated volume caps).

## 8. AI Assistance Audit Log (Mandatory)
Antigravity ran **Gemini 4 Hydrogen (XHigh)**. Claude and ChatGPT were used for problem selection, prompt design and phase reviews; Antigravity wrote the code. Documented flaws ([AI_NOTES.md](AI_NOTES.md)):
1. **R1 self-blocking cure sells (Entry 1):** Symptom: Phase 0 blocked restricted `SELL`s with `BUY`s. Diagnosis: newly restricted holdings became unsellable, deadlocking cures. Fix: block `BUY`s only; allow cure `SELL`s.
2. **Crash fixture errors (Entry 4):** Symptom/Diagnosis: initial test started in breach (`ISS_B 80%>30%`), and proposed fix crashed held issuers (shrinking weights with NAV). Fix: crash **other** holdings `50%` (`ISS_A 28%->37.84%`).
3. **Fee-drag `elif` loophole (Entry 6):** Symptom: `FractionBreachOracle` caught `6` sub-IG breaches (`seq=12095`). Diagnosis: `R4`'s `pre_v==0` guard sat in `elif` after `Side.BUY`, bypassed when IG buys shrank NAV. Fix: unconditional `if`.
