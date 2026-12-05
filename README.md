# Yubi Engineering Campus Challenge (Problem 5): Autonomous Portfolio Management System

Deterministic, multi-agent Indian corporate bond portfolio management across **50 client accounts** over a **2-year (504-day) horizon**, built around strict structural separation:

> **Agents PROPOSE. A deterministic, non-LLM Compliance Gate DISPOSES.**  
> Only `ComplianceGate` holds the private write capability (`_GateWriteToken`) to mutate the `Ledger`.

> **Synthetic Data Disclaimer:** All bonds, ratings, yields, client holdings, and corporate events are synthetically generated at runtime from a seed and config (`configs/default.json`). Transition probabilities and spreads are stylized and **not calibrated to S&P historical data**. No external network or API keys are required or permitted at runtime.

---

## Architecture & Daily Execution Flow

```text
  [MarketSimulator]  (Vasicek base rate + credit spreads + Markov transitions + shocks)
          │
          ▼  (step_day -> DCF pricing -> coupons & maturity redemptions)
  [DriftMonitor]     (Daily MTM check -> flags passive breaches same day: COMPLIANT -> CURE)
          │
          ▼  (for CURE / UNRESOLVABLE_BREACH clients; deadline = next trading day)
  [CureEngine]       (Forced sells ranked by lowest liquidity_cost_bps; I9 reducing only)
          │
          ▼  (Read-only frozen views -> heuristic + adversarial proposers)
  [ComplianceGate]   (R0..R6 exact integer/Decimal evaluation -> APPROVE/REJECT + latency_ns)
          │
          ├──(APPROVE)──▶ [Ledger] (_GateWriteToken enforced; integer paise I12 conservation)
          └──(ALL)──────▶ [AuditLog] (Append-only SHA-256 hash chain over canonical JSON)
          │
          ▼  (Post-run verification)
  [FractionBreachOracle] (Independent exact fractions.Fraction replay oracle)
```

---

## One-Command Execution (`< 3 minutes`, Zero Network, Zero API Keys)

**Evaluation command note:** `make run` (or `python -m src.report.cli run` inside Windows without GNU `make`) is the primary **evaluation command**. The `< 3 minutes` offline runtime budget applies to default `make run` (`configs/default.json`: `50` clients, `50` bonds, `504` days, `attacks=2`). `make bench` (`20` parallel seeds), `make perf` (statistical repeats), `make sweep` (`25x25..200x200` measured sweep; `500`-client `10x` runtime `344.5s` is **projected from a fitted curve, not measured**), `make stress`, and `make demo-live` are supplemental analysis harnesses.

```bash
# 1. Production container (installs runtime-only requirements.lock, runs offline)
docker build -t yubi-challenge-ps5 . && docker run --rm --network=none yubi-challenge-ps5

# 2. POSIX Makefile evaluation command
make run

# 3. Direct Python module execution (Windows / uv / clean venv)
uv run python -m src.report.cli run
# or
python -m src.report.cli run --config configs/default.json --attacks 2
```

### Expected Output (`seed=42`, `configs/default.json`, `attacks=2`)
```text
==================== FINAL DEMO SUMMARY ====================
  Gate-Allowed Breaches: 0 (Baseline Breaches: 12720)
  Oracle Disagreements : 0
  Audit Verification   : PASS (SHA-256 chain valid)
  Audit Head Hash      : 103e4d4926260723c9d0022b05808985dd8b6977785acbceb14d9b4700e02afa
  Ledger State Hash    : 9a76cdbabad2c0f854476e64507f9cd764c1ffd9a95a75f0971666c9e68735a9
  Single-Process Time  : ...s (baseline=...s)
  HTML Report          : reports/report.html
  Audit Bundle         : reports/last_run_audit.json
============================================================
```

---

## Makefile Targets & Verification Commands

| Target / Command | Purpose |
| :--- | :--- |
| `make run` (`python -m src.report.cli run`) | **Evaluation command.** Runs the 50-client × 504-day single-process gated simulation + paired baseline comparison, writes `reports/report.html` and `reports/last_run_audit.json`. |
| `make bench` (`python -m src.report.cli bench`) | Runs `20` parallel seeds (`attacks=2`) across gated vs `R1–R6` disabled baseline with `95%` t-distribution confidence intervals. |
| `make stress` (`python -m src.report.cli stress`) | Runs 4 stress scenarios (`rate_plus_300bps`, `sector_default_cluster`, `multi_bond_liquidity_freeze`, `downgrade_wave`). |
| `make perf` (`python -m scripts.perf`) | Runs `10` single-process repeats (`PERF_REPEATS=5` in CI) reporting median, IQR, min, max, and bootstrap `95%` median CI for gated vs baseline separately. |
| `make sweep` (`python -m scripts.scale_sweep`) | Dynamic workload scaling sweep across `25x25`, `50x50`, `100x100`, `200x200` over `504` days with power-law fit. |
| `make verify-audit` | Cryptographically verifies `reports/last_run_audit.json` hash chain and full ledger replay parity. |
| `make demo-live` (`python -m scripts.demo_live`) | Live defense walkthrough: `--max-issuer-bps 2500`, `--max-sector-bps 1500`, disabling `R5` to watch `test_I1` fail, and restoring cleanly. |
| `make test` (`uv run pytest -v`) | Full automated suite (`invariants/`, `property/`, `adversarial/`, `unit/`). Tests route artifacts to `tmp_path` and never overwrite `reports/`. |
| `make lint` | Runs `ruff check src tests scripts` and `mypy --strict src tests scripts`. |
| `make docker` | Builds `Dockerfile` and executes `--network=none` container offline. |

Extra diagnostic commands:
```bash
uv run python -m src.report.cli explain <proposal_id>
uv run python -m scripts.run_mutants          # Rule R0..R6, boundary B01..B14, and hardening mutants
uv run pytest tests/unit/test_group1_upgrades.py -k examples
```

---

## Repository Layout
```text
yubi-challenge-/
├── .github/workflows/ci.yml  # CI: ruff, mypy --strict, AST float check, pytest, 5x perf, 2x offline Docker hash parity
├── .dockerignore             # Excludes .venv, .git, reports, caches, tests from image build context
├── configs/default.json      # Versioned RuleSetConfig + shock schedule + buffer/sizing defaults
├── examples/                 # Hand-made bonds.csv & clients.csv external schema samples
├── Dockerfile                # Pinned python:3.12.15-slim runtime-only container (pip -r requirements.lock)
├── Makefile                  # run, bench, stress, verify-audit, perf, sweep, demo-live, test, lint, docker
├── pyproject.toml / uv.lock  # Pinned Python 3.12 dependencies + dev suite
├── requirements.lock         # Pinned runtime-only dependencies for Docker & clean installs
├── AI_NOTES.md               # Running log of real bugs caught & diagnosed
├── DEFENSE.md                # Live technical defense guide, rule/mutant map, and modified-constraints cookbook
├── SUBMISSION.md             # Concise engineering write-up (<= 800 words)
├── scripts/                  # perf.py, scale_sweep.py, demo_live.py, run_mutants.py
├── src/                      # Modular domain, market, data, compliance, agents, ledger, engine, report
└── tests/                    # invariants/ (I1..I13), property/, adversarial/, unit/
```
