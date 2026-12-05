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
2. **Drift:** `DriftMonitor` flags breaches (`COMPLIANT->CURE`, next-day deadline) without early escalation.
3. **Cure:** Emits violation-reducing sells ranked by lowest `liquidity_cost_bps`.
4. **Proposals:** Uncured breaches freeze buys (`UNRESOLVABLE_BREACH`); `YieldSeeking`, `DurationTargeting`, `Rebalance`, `AdversarialProposer` act via frozen views on `ComplianceGate`.
5. **Ablations & Combined Effect:** Single-change ablations: `5%` buffer cuts intraday flags (`4,162->124`), not EOD days (`707->811`), return (`13.15%->11.74%`); `N=3` lowers `seed 42` cure mean (`6.35->5.15d`, `unres 77->75`); `200 bps` `{BB, BB-}` cap (`seed 303` single-seed study) lifts return (`7.82%->8.70%` `attacks=2`; `8.71%` `attacks=7`). Combined defaults (`seed 42`) yield `133` episodes, `821` client-days, `80` unresolvable, `11.7107%` return, `1.5456` Sharpe vs earlier `124/811/77`, `11.7433%`, `1.5574`—plainly not an improvement on `seed 42`.

## 3. User Interface Design wherever applicable
CLI (`run`, `bench`, `stress`, `perf`, `sweep`, `verify-audit`, `explain <id>`) outputs `rf=0.0%`, rule traces, and metrics; `run` writes offline light/dark `reports/report.html` (inline SVG charts).

## 4. System Architecture & Technical Approach
Proposers lack `Ledger` write access; mutations need `ComplianceGate`'s `_GateWriteToken`. Gate computes `w = value/NAV; V = sum over issuers max(0, w-cap) + sum over sectors max(0, w-cap) + max(0, w_subIG-cap) + weights of disallowed/restricted holdings` (+ lowest-bucket excess), verified by `FractionBreachOracle`. Integer paise eliminates cash/fee/cap rounding drift; 28-digit `Decimal` prices DCF; SHA-256 canonical JSON chains enable `verify-audit`.

## 5. Invariants, Concurrency & Edge Conditions
Invariants I1–I13 enforce concentration, rating, restriction, cash, short, liquidity, turnover, isolation, determinism, conservation, and hash chaining. `ComplianceGate` is **sequential** (`ProcessPoolExecutor` shards `bench`/`stress`). Ninety-two tests (`Hypothesis` `derandomize=True`, `examples/*.csv`, unseen seeds `7777/12345/99991`, `1x1/10x20/200x100`, CLI overrides, cache invalidation, `I10` AST/attempt checks) cover `NaN`, defaults/maturities, tampered audits, split orders, 1-paisa bounds, and 50%-crash drift, killing `29/29` mutants.

## 6. Empirical Benchmarks & Performance Metrics
Windows AMD64, Python 3.12.15, 16 logical (12 physical) cores, `configs/default.json` (`50` clients/bonds, `504d`, `5 bps` fee, `5%` buffer, `N=3`, `200 bps` bucket, `rf=0.0%`), `0` oracle disagreements. Synthetic seeded stylized data (**not S&P-calibrated**). Timings vary by host/run.
- **CI Docker `make run` (`--network=none`, `seed=42`, `attacks=2`):** `13–26s` across identical-code runs `47360176340` (`1b5f78b`: `11s` build, `16s` run, `p50=2.11us`, `p95=31.47us`, `p99=38.43us`), `47361661161` (`4c13a9e`: `10s` build, `26s` run, `p50=3.47us`, `p95=51.78us`, `p99=64.06us`), `47566568655` (`c07483b`: `8s` build, `13s` run, `p50=1.56us`, `p95=25.23us`, `p99=30.42us`, `134,362.5 dec/s`), identical hashes vs Windows.
- **Windows single-process `python -m src.report.cli run` & `10`-repeat `perf` (`seed=42`, `attacks=2`):** CLI runs `53–77s` wall; `perf` gated median `26.181s` (`IQR=11.723s`, `[12.498..28.134]`), bootstrap `95%` median CI `[12.835..27.564]s`, `p50=8.400us` (`CI=[3.400..8.950]`), `p95=92.550us`, `p99=146.350us`, `34,180.5 dec/s`; baseline median `17.621s` (`IQR=9.259s`), `p50=53.150us`, `13,689.4 dec/s`. `76,805` proposals (`11,448` approved), `0` breaches, `133` episodes / `821` days, `80` unresolvable, `11.7107%` return, `1.5456` Sharpe (Baseline: `12,720` breaches); flags OFF `035ff0ed...`/`6bfebde5...`.
- **20-seed parallel `bench` (`attacks=2`, `16` workers, `177–349s`):** Gated `0` breaches, `122.05±50.35` episodes, `1,481.05±2,058.49` EOD days, `45.10±20.86` unresolvable, multi-worker contention `p99=2,568.32–4,116.78us`, return `11.68±1.57%` (`CI95=[10.94..12.41]%`), Sharpe `1.58±0.25` (`[1.46..1.69]`); Baseline `13,107.50±1,251.90` breaches, return `14.20±1.89%`, Sharpe `1.72±0.24` (`[1.61..1.84]`; likely reflects uncapped illiquid/sub-IG carry, Sharpe CIs overlap).
- **Stress (`seed=42`):** `0` breaches (`rate_plus_300bps`, `sector_default_cluster`, `multi_bond_liquidity_freeze`, `downgrade_wave`).

## 7. Trade-Off Analysis & Scalability Limits
- **Limitation:** Unresolvable breaches (`45.10/run`: `INSUFFICIENT_LIQUIDITY`, `DEFAULTED_HOLDING`) freeze buys because defaulted/volume-capped bonds cannot sell (`seed 303` single-seed study: `INDBOND_012` defaulted day `45`, `10` holders, `4,590` defaulted days, return `7.82%->8.70%` `attacks=2`; `8.71%` `attacks=7`).
- **10x Scale:** Measured curve (`504d`): `25x25: 28.51s`, `50x50: 52.58s`, `100x100: 77.42s`, `200x200: 173.44s`; fit $T=1.894 \cdot C^{0.837}$ yields `344.5s` at `C=500` (projected from a fitted curve, not measured; `100->200` accelerates `2.24x` on `2.54x` proposals). Fix: incremental `Ledger` exposures, `client_id` sharding.

## 8. AI Assistance Audit Log (Mandatory)
Antigravity ran **Gemini 4 Hydrogen (XHigh)**. Claude and ChatGPT were used for problem selection, prompt design and phase reviews; Antigravity wrote the code. Documented flaws ([AI_NOTES.md](AI_NOTES.md)):
1. **R1 self-blocking cures (Entry 1):** Restricted `SELL`s blocked alongside `BUY`s deadlocked `CureEngine`; fixed to block `BUY`s only.
2. **Crash fixtures (Entry 4):** Started in breach and crashed held issuers (shrinking weights with NAV); fixed by crashing other holdings `50%` (`ISS_A 28%->37.84%`).
3. **Fee-drag `elif` (Entry 6):** Oracle caught `6` sub-IG breaches (`seq=12095`) bypassed on IG buys shrinking NAV; fixed with unconditional `if`.
4. **Test isolation (Entry 12):** CLI test omitted `--audit-out`, overwriting `reports/last_run_audit.json`; routed to `tmp_path`.
