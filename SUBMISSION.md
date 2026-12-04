**Submission Header:** Problem 5 – Autonomous Portfolio Management System  
**Candidate Name:** [Candidate Full Name]  
**Institution & Roll Identifier:** [College Name | Roll Number]  
**GitHub Repository Link:** [Public GitHub URL]  
**Target Commit Hash:** see submission message

## 1. Problem Definition
Multi-agent fixed-income management across 50 accounts over 504 trading days pits return-seeking and adversarial agents against rate shocks, downgrades, defaults, and liquidity freezes. **"Zero breaches"** strictly means **zero gate-allowed breaches**: zero `APPROVED` trades introducing a violation (`pre_v=0, post_v>0`), failing to strictly reduce an active violation (`post_v>=pre_v>0`), or violating cash, short-sale, restriction, freeze, liquidity, or turnover limits.

## 2. Solution Approach with Usecase
Daily orchestration separates untrusted proposers from deterministic custody:
1. **Market Step:** Reprice 50 INR corporate bonds under Vasicek base rates (50 bps floor), spreads, transitions, shocks, coupons, and maturities.
2. **Pre-Cure Drift Assessment:** `DriftMonitor` flags compliant accounts out of compliance (`COMPLIANT->CURE`, next-day deadline) without early escalation.
3. **Cure Execution:** `CureEngine` emits violation-reducing sells ranked by lowest `liquidity_cost_bps`.
4. **Escalation & Proposals:** Uncured deadline breaches freeze buys (`UNRESOLVABLE_BREACH`); three heuristics (`YieldSeeking`, `DurationTargeting`, `Rebalance`) plus `AdversarialProposer` act on frozen views through `ComplianceGate`.
5. **Buffer Trade-off:** A `5%` (`500 bps`) soft-limit buffer cuts intraday flags (`4,162->124`), not EOD days in breach (`707->811` client-days), costing return (`13.15%->11.74%`).

## 3. User Interface Design wherever applicable
CLI reports (`make run`, `make bench`, `python -m src`) print `rf=0.0%`, single-process vs parallel latencies, breach causes, Sharpe, and turnover for headless offline execution (`--network=none`).

## 4. System Architecture & Technical Approach
Proposers hold no `Ledger` access; mutations require `ComplianceGate`'s private `_GateWriteToken`. Compliance computes `w = value/NAV` and `V = sum over issuers max(0, w-cap) + sum over sectors max(0, w-cap) + max(0, w_subIG-cap) + weights of disallowed/restricted holdings`, verified post-run by `FractionBreachOracle` (`fractions.Fraction`). Integer paise eliminates rounding drift in cash, fees (`(notional*fee_bps+5000)//10000`), and cross-multiplied caps, 28-digit `Decimal` handles DCF pricing cleanly without floats, and a canonical-JSON SHA-256 hash chain makes every decision tamper-evident.

## 5. Invariants, Concurrency & Edge Conditions
Invariants I1–I13 enforce concentration/rating/restriction caps, cash/short/liquidity/turnover bounds, audit/drift/cure behavior, isolation, determinism, conservation, and hash chaining. `ComplianceGate` is **single-threaded and sequential** (`ProcessPoolExecutor` shards seeds only in `make bench`). Seventy-one tests (`Hypothesis` `derandomize=True`, external loaders, zero-clients) cover adversarial edge cases—`NaN`/missing prices, defaulted/matured bonds, tampered audit log, split orders dodging caps, exact inclusive boundaries, zero-cash traps, and 50%-crash drift—killing `10/10` rule and `12/12` boundary mutants.

## 6. Empirical Benchmarks & Performance Metrics
Environment: Windows AMD64, Python 3.12.15, 16 logical cores (12 physical), `configs/default.json` (`50` clients, `50` bonds, `504` days, `5 bps` fee, `5%` buffer, `rf=0.0%`), `0` oracle disagreements. All data are synthetic and seeded; transition matrix and spreads are stylized and **not calibrated to S&P**. Container run not yet timed locally.
- **Single-process (`make run`, seed `42`, `2` attacks/client/day):** `29.782s` runtime (`33.262s` wall); `80,229` proposals (`10,855` approved); `0` gate/oracle breaches; latency `p50=37.40us`, `p95=111.20us`, `p99=210.32us`, gate-only `20,824.3 dec/s` (E2E `2,693.9 dec/s`); passive `124` episodes / `811` EOD client-days, `77` unresolvable (`INSUFFICIENT_LIQUIDITY`); return `11.7433%`, vol `3.6076%`, Sharpe `1.5574`, max DD `4.7695%`.
- **Parallel 5-seed (`make bench`, seeds `42,101,202,303,404`, `7` attacks, `10` workers, `wall=96.034s`):**
  - **Gated:** `0` gate breaches; `120.00±89.56` episodes; `1,383.60±1,970.95 [193..4,864]` EOD client-days; `35.80±25.84 [10..77]` unresolvable; `p50=34.90us`, `p95=105.98us`, `p99=1,491.14us` (parallel contention); return `11.71±2.38%`, Sharpe `1.70±0.41`.
  - **Baseline (`R1–R6` disabled via `RuleSetConfig`):** `20,556.60±1,485.52` breaches; return `14.24±2.01%`, Sharpe `1.85±0.28`, turnover `565.37%`. The ~2.5-point return gap **likely reflects** uncapped illiquid/sub-IG carry without forced cures; Sharpe ranges overlap (`1.85±0.28` vs `1.70±0.41`), so the Sharpe gap is not significant.

## 7. Trade-Off Analysis & Scalability Limits
- **Known Limitation:** Unresolvable breaches (`35.80/run` mean: `INSUFFICIENT_LIQUIDITY`, `DEFAULTED_HOLDING`) freeze buys rather than violating zero-liquidity/default rules. On seed `303`, `INDBOND_012` defaulted on day `45` across `10` holders (`4,590` `DEFAULTED_HOLDING` client-days of `4,864`).
- **10x Scale Bottlenecks:** Projected (linear extrapolation, not measured): ~`300s` from ~`30s`, driven by profiled hotspots in `evaluate_client_compliance`, `FractionBreachOracle`, and `clone_client_account` / `get_client_view`. Remediation: incremental exposure tracking in `Ledger` and `client_id` sharding (needing a shared coordinator for per-bond volume limits).

## 8. AI Assistance Audit Log (Mandatory)
Antigravity ran **Gemini 4 Hydrogen (XHigh)**. Claude and ChatGPT were used for problem selection, prompt design and phase reviews; Antigravity wrote the code. Documented flaws ([AI_NOTES.md](AI_NOTES.md)):
1. **R1 self-blocking cure sells (Entry 1):** Symptom: restricted holdings triggered permanent `CURE` deadlocks. Diagnosis: `R1` blocked `SELL`s alongside `BUY`s, blocking `CureEngine` liquidations. Fix: restrict `BUY`s only, allowing cure `SELL`s.
2. **Crash fixture issuer error (Entry 4):** Symptom: crash test started in breach and crashing held issuers reduced weights. Diagnosis: `ISS_B` began at `80%` (`>30%` cap) and crashing held bonds shrinks numerator with NAV. Fix: set `ISS_A` `28%`, others `52%`, cash `20%`, crashing **other** holdings `50%` (`ISS_A->37.84%`).
3. **Fee-drag `elif` loophole (Entry 6):** Symptom: `FractionBreachOracle` caught `6` sub-IG breaches (`14.9998%->15.000189%`, `seq=12095`). Diagnosis: `R4`'s `pre_v==0` guard sat inside `elif` after `Side.BUY`, bypassed on IG buys shrinking `NAV`. Fix: unconditional `if` check.
