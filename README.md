# Yubi Engineering Campus Challenge (Problem 5): Autonomous Portfolio Management System

Deterministic, multi-agent Indian corporate bond portfolio management across **50 client accounts** over a **2-year (504-day) horizon**, built around strict structural separation:

> **Agents PROPOSE. A deterministic, non-LLM Compliance Gate DISPOSES.**  
> Only the `ComplianceGate` holds the private write capability to mutate the `Ledger`.

---

## Architecture & Daily Execution Flow

```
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

```bash
# 1. Production container (runs `make run` offline)
docker build -t yubi-challenge-ps5 . && docker run --rm --network=none yubi-challenge-ps5

# 2. Local Makefile run (bounded adversarial load: 50 clients, 504 days gated run, <= 60s)
make run

# 3. Direct Python module fallback (with uv or activated Python 3.12 venv)
uv run python -m src.report.cli run
# or
python -m src run
```

### Separate Benchmark & Verification Commands
```bash
# Full-load 5-seed benchmark suite (7 attack vectors/client/day + baseline comparison)
make bench        # or: uv run python -m src.report.cli bench

# Full invariant, Hypothesis property, adversarial, and unit test suite
make test         # or: uv run pytest -v

# Lint and strict static type checks
make lint         # or: uv run ruff check src tests && uv run mypy src tests
```

---

## Repository Layout
```text
yubi-challenge-ps5/
├── .github/workflows/ci.yml  # CI: lint, typecheck, pytest, timed docker build + make run
├── configs/default.json      # Versioned RuleSetConfig + shock schedule + buffer defaults
├── Dockerfile                # Pinned python:3.12.15-slim runtime-only container
├── Makefile                  # run, bench, test, lint, docker targets
├── pyproject.toml / uv.lock  # Pinned Python 3.12 dependencies
├── requirements.lock         # Pinned runtime-only dependencies for Docker
├── AI_NOTES.md               # Running log of real bugs caught & diagnosed
├── SUBMISSION.md             # Technical write-up (<= 800 words)
├── src/                      # Modular domain, market, data, compliance, agents, ledger, engine, report
└── tests/                    # invariants/ (I1..I13), property/, adversarial/, unit/
```
