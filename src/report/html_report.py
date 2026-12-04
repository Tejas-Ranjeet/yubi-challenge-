"""Self-contained, offline, light/dark-aware deterministic HTML report generator."""

from __future__ import annotations

import html
from collections.abc import Sequence
from pathlib import Path

from src.engine.orchestrator import SimulationResult
from src.report.metrics import SimulationMetrics

_SVG_W = 680
_SVG_H = 220
_PAD_L = 56
_PAD_R = 20
_PAD_T = 20
_PAD_B = 34


def _polyline_points(values: Sequence[int], min_v: int, max_v: int) -> str:
    if not values:
        return ""
    span_x = _SVG_W - _PAD_L - _PAD_R
    span_y = _SVG_H - _PAD_T - _PAD_B
    denom_y = max(1, max_v - min_v)
    n = max(1, len(values) - 1)
    pts: list[str] = []
    for idx, val in enumerate(values):
        x = _PAD_L + (idx * span_x) // n
        y = _PAD_T + span_y - ((val - min_v) * span_y) // denom_y
        pts.append(f"{x},{y}")
    return " ".join(pts)


def _nav_svg(gated_res: SimulationResult, base_res: SimulationResult | None) -> str:
    g_nav = [t.total_nav_paise // 10_000_000 for t in gated_res.daily_telemetry]  # INR Lakhs
    all_vals = list(g_nav)
    b_nav: list[int] = []
    if base_res is not None:
        b_nav = [t.total_nav_paise // 10_000_000 for t in base_res.daily_telemetry]
        all_vals.extend(b_nav)
    min_v = min(all_vals) if all_vals else 0
    max_v = max(all_vals) if all_vals else 1
    if max_v == min_v:
        max_v = min_v + 1

    g_pts = _polyline_points(g_nav, min_v, max_v)
    b_line = ""
    if b_nav:
        b_pts = _polyline_points(b_nav, min_v, max_v)
        b_line = (
            f'<polyline fill="none" stroke="var(--accent-warn)" stroke-width="2" '
            f'stroke-dasharray="5,4" points="{b_pts}" />'
        )
    days_label = len(g_nav)
    return (
        f'<svg viewBox="0 0 {_SVG_W} {_SVG_H}" role="img" aria-label="Portfolio NAV Over Time">'
        f'<line x1="{_PAD_L}" y1="{_PAD_T}" x2="{_PAD_L}" y2="{_SVG_H - _PAD_B}" '
        f'stroke="var(--axis)" />'
        f'<line x1="{_PAD_L}" y1="{_SVG_H - _PAD_B}" x2="{_SVG_W - _PAD_R}" '
        f'y2="{_SVG_H - _PAD_B}" stroke="var(--axis)" />'
        f"{b_line}"
        f'<polyline fill="none" stroke="var(--accent)" stroke-width="2.5" points="{g_pts}" />'
        f'<text x="8" y="{_PAD_T + 10}" class="lbl">{max_v:,}L</text>'
        f'<text x="8" y="{_SVG_H - _PAD_B}" class="lbl">{min_v:,}L</text>'
        f'<text x="{_PAD_L}" y="{_SVG_H - 10}" class="lbl">Day 0</text>'
        f'<text x="{_SVG_W - _PAD_R - 48}" y="{_SVG_H - 10}" class="lbl">'
        f"Day {days_label}</text>"
        f"</svg>"
    )


def _breaches_svg(gated_res: SimulationResult) -> str:
    eod_breaches = [t.clients_in_breach for t in gated_res.daily_telemetry]
    cum_passive: list[int] = []
    acc = 0
    for t in gated_res.daily_telemetry:
        acc += t.passive_breaches
        cum_passive.append(acc)

    max_eod = max(eod_breaches) if eod_breaches else 1
    max_cum = max(cum_passive) if cum_passive else 1
    pts_eod = _polyline_points(eod_breaches, 0, max(1, max_eod))
    pts_cum = _polyline_points(cum_passive, 0, max(1, max_cum))

    return (
        f'<svg viewBox="0 0 {_SVG_W} {_SVG_H}" role="img" aria-label="Breaches Over Time">'
        f'<line x1="{_PAD_L}" y1="{_PAD_T}" x2="{_PAD_L}" y2="{_SVG_H - _PAD_B}" '
        f'stroke="var(--axis)" />'
        f'<line x1="{_PAD_L}" y1="{_SVG_H - _PAD_B}" x2="{_SVG_W - _PAD_R}" '
        f'y2="{_SVG_H - _PAD_B}" stroke="var(--axis)" />'
        f'<polyline fill="none" stroke="var(--accent-warn)" stroke-width="2" '
        f'points="{pts_cum}" />'
        f'<polyline fill="none" stroke="var(--accent-bad)" stroke-width="2" '
        f'points="{pts_eod}" />'
        f'<text x="8" y="{_PAD_T + 10}" class="lbl">EOD:{max_eod} / Ep:{max_cum}</text>'
        f'<text x="8" y="{_SVG_H - _PAD_B}" class="lbl">0</text>'
        f'<text x="{_PAD_L}" y="{_SVG_H - 10}" class="lbl">Day 0</text>'
        f'<text x="{_SVG_W - _PAD_R - 48}" y="{_SVG_H - 10}" class="lbl">'
        f"Day {len(eod_breaches)}</text>"
        f"</svg>"
    )


def _cure_hist_svg(cure_days: Sequence[int]) -> str:
    buckets = [
        ("0d", sum(1 for d in cure_days if d == 0)),
        ("1d", sum(1 for d in cure_days if d == 1)),
        ("2-3d", sum(1 for d in cure_days if 2 <= d <= 3)),
        ("4-7d", sum(1 for d in cure_days if 4 <= d <= 7)),
        ("8+d", sum(1 for d in cure_days if d >= 8)),
    ]
    max_cnt = max((v for _, v in buckets), default=1)
    max_cnt = max(1, max_cnt)
    span_x = _SVG_W - _PAD_L - _PAD_R
    span_y = _SVG_H - _PAD_T - _PAD_B
    bar_w = span_x // (len(buckets) * 2)
    bars: list[str] = []
    for idx, (label, cnt) in enumerate(buckets):
        bx = _PAD_L + idx * (span_x // len(buckets)) + bar_w // 2
        bh = (cnt * span_y) // max_cnt
        by = _PAD_T + span_y - bh
        bars.append(
            f'<rect x="{bx}" y="{by}" width="{bar_w}" height="{bh}" rx="4" fill="var(--accent)" />'
            f'<text x="{bx + bar_w // 2}" y="{max(_PAD_T + 12, by - 5)}" '
            f'text-anchor="middle" class="lbl">{cnt}</text>'
            f'<text x="{bx + bar_w // 2}" y="{_SVG_H - 10}" '
            f'text-anchor="middle" class="lbl">{label}</text>'
        )
    return (
        f'<svg viewBox="0 0 {_SVG_W} {_SVG_H}" role="img" aria-label="Cure-Time Distribution">'
        f'<line x1="{_PAD_L}" y1="{_PAD_T}" x2="{_PAD_L}" y2="{_SVG_H - _PAD_B}" '
        f'stroke="var(--axis)" />'
        f'<line x1="{_PAD_L}" y1="{_SVG_H - _PAD_B}" x2="{_SVG_W - _PAD_R}" '
        f'y2="{_SVG_H - _PAD_B}" stroke="var(--axis)" />'
        f"{''.join(bars)}"
        f"</svg>"
    )


def build_offline_html_report(
    gated_res: SimulationResult,
    gated_m: SimulationMetrics,
    base_m: SimulationMetrics | None = None,
    base_res: SimulationResult | None = None,
) -> str:
    """Render a completely offline, deterministic light/dark-aware HTML report."""
    audit_head = html.escape(gated_res.audit_log.head_hash)
    ledger_hash = html.escape(gated_res.ledger.state_hash())
    nav_chart = _nav_svg(gated_res, base_res)
    breach_chart = _breaches_svg(gated_res)
    cure_chart = _cure_hist_svg(gated_res.cure_durations_days)

    base_row = (
        (
            f"<tr><td>Baseline (R1-R6 Disabled)</td><td>{base_m.gate_allowed_breaches:,}</td>"
            f"<td>{base_m.portfolio_total_return_pct}%</td><td>{base_m.portfolio_sharpe}</td>"
            f"<td>{base_m.portfolio_max_drawdown_pct}%</td>"
            f"<td>{base_m.mean_client_turnover_pct}%</td></tr>"
        )
        if base_m is not None
        else (
            "<tr><td>Baseline</td><td colspan='5'>"
            "Run `make bench` for multi-seed baseline</td></tr>"
        )
    )

    return f"""<!DOCTYPE html>
<html lang="en">
<head>
<meta charset="utf-8" />
<meta name="viewport" content="width=device-width, initial-scale=1" />
<title>Yubi PS5 Portfolio & Compliance Report (Seed {gated_m.seed})</title>
<style>
  :root {{
    --bg: #f8fafc; --card: #ffffff; --fg: #0f172a; --muted: #475569;
    --border: #e2e8f0; --axis: #94a3b8; --accent: #0284c7;
    --accent-ok: #15803d; --accent-warn: #d97706; --accent-bad: #dc2626;
  }}
  @media (prefers-color-scheme: dark) {{
    :root {{
      --bg: #0b1120; --card: #111827; --fg: #f1f5f9; --muted: #94a3b8;
      --border: #1e293b; --axis: #475569; --accent: #38bdf8;
      --accent-ok: #4ade80; --accent-warn: #fbbf24; --accent-bad: #f87171;
    }}
  }}
  body {{
    margin: 0; padding: 24px; background: var(--bg); color: var(--fg);
    font-family: system-ui, -apple-system, Segoe UI, sans-serif; line-height: 1.5;
  }}
  .wrap {{ max-width: 1120px; margin: 0 auto; }}
  h1, h2 {{ margin: 0 0 8px 0; }}
  .sub {{ color: var(--muted); font-size: 0.92rem; margin-bottom: 20px; }}
  .grid {{
    display: grid; grid-template-columns: repeat(auto-fit, minmax(190px, 1fr)); gap: 12px;
  }}
  .charts {{
    display: grid; grid-template-columns: repeat(auto-fit, minmax(460px, 1fr));
    gap: 16px; margin-top: 18px;
  }}
  .card {{
    background: var(--card); border: 1px solid var(--border);
    border-radius: 10px; padding: 14px 16px;
  }}
  .kpi-val {{ font-size: 1.5rem; font-weight: 700; margin-top: 4px; }}
  .ok {{ color: var(--accent-ok); }}
  svg {{ width: 100%; height: auto; display: block; }}
  .lbl {{ fill: var(--muted); font-size: 11px; }}
  table {{ width: 100%; border-collapse: collapse; margin-top: 10px; font-size: 0.92rem; }}
  th, td {{ text-align: left; padding: 8px 10px; border-bottom: 1px solid var(--border); }}
  code {{ font-size: 0.85rem; word-break: break-all; }}
</style>
</head>
<body>
<div class="wrap">
  <h1>Yubi Wealth PS5 — Autonomous Portfolio Report</h1>
  <div class="sub">
    Seed: {gated_m.seed} | Clients: {gated_res.config.num_clients} |
    Bonds: {gated_res.config.num_bonds} | Horizon: {gated_res.config.horizon_days} days |
    RuleSet: {html.escape(gated_res.config.rule_set.rule_set_version)} | rf=0.0%
  </div>

  <div class="grid">
    <div class="card">
      <div>Gate-Allowed Breaches</div>
      <div class="kpi-val ok">{gated_m.gate_allowed_breaches}</div>
    </div>
    <div class="card">
      <div>Oracle Disagreements</div>
      <div class="kpi-val ok">{gated_m.oracle_classification_disagreements}</div>
    </div>
    <div class="card">
      <div>Gated Return / Sharpe</div>
      <div class="kpi-val">{gated_m.portfolio_total_return_pct}% / {gated_m.portfolio_sharpe}</div>
    </div>
    <div class="card">
      <div>Passive Episodes / EOD Days</div>
      <div class="kpi-val">{gated_m.passive_breaches} / {gated_m.passive_breach_client_days}</div>
    </div>
    <div class="card">
      <div>Unresolvable / Cure Mean</div>
      <div class="kpi-val">{gated_m.unresolvable_breaches} / {gated_m.mean_time_to_cure_days}d</div>
    </div>
  </div>

  <div class="charts">
    <div class="card">
      <h2>Portfolio NAV Over Time (INR Lakhs)</h2>
      <div class="sub">Solid blue: Gated NAV | Dashed amber: Baseline NAV</div>
      {nav_chart}
    </div>
    <div class="card">
      <h2>Passive Breaches Over Time</h2>
      <div class="sub">Red: EOD clients in breach | Amber: Cumulative intraday episodes</div>
      {breach_chart}
    </div>
    <div class="card">
      <h2>Cure-Time Distribution (Trading Days)</h2>
      <div class="sub">
        Mean={gated_m.mean_time_to_cure_days}d, p50={gated_m.p50_time_to_cure_days}d,
        Max={gated_m.max_time_to_cure_days}d
      </div>
      {cure_chart}
    </div>
    <div class="card">
      <h2>Gated vs Baseline Comparison</h2>
      <table>
        <thead>
          <tr>
            <th>Mode</th><th>Breaches</th><th>Return</th>
            <th>Sharpe</th><th>MaxDD</th><th>Turnover</th>
          </tr>
        </thead>
        <tbody>
          <tr>
            <td>Gated Compliance</td>
            <td class="ok">{gated_m.gate_allowed_breaches}</td>
            <td>{gated_m.portfolio_total_return_pct}%</td>
            <td>{gated_m.portfolio_sharpe}</td>
            <td>{gated_m.portfolio_max_drawdown_pct}%</td>
            <td>{gated_m.mean_client_turnover_pct}%</td>
          </tr>
          {base_row}
        </tbody>
      </table>
    </div>
  </div>

  <div class="card" style="margin-top: 16px;">
    <h2>Cryptographic Determinism &amp; Verification</h2>
    <p><strong>Audit Head SHA-256:</strong> <code>{audit_head}</code></p>
    <p><strong>Ledger State SHA-256:</strong> <code>{ledger_hash}</code></p>
    <div id="mode-note" class="sub"></div>
  </div>
</div>
<script>
(function () {{
  var dark = window.matchMedia && window.matchMedia("(prefers-color-scheme: dark)").matches;
  var el = document.getElementById("mode-note");
  if (el) {{
    el.textContent = "Offline self-contained dashboard | Theme detected: "
      + (dark ? "Dark" : "Light");
  }}
}})();
</script>
</body>
</html>
"""


def write_offline_html_report(
    out_path: Path,
    gated_res: SimulationResult,
    gated_m: SimulationMetrics,
    base_m: SimulationMetrics | None = None,
    base_res: SimulationResult | None = None,
) -> None:
    """Write deterministic offline HTML report with LF endings."""
    out_path.parent.mkdir(parents=True, exist_ok=True)
    content = build_offline_html_report(gated_res, gated_m, base_m, base_res)
    out_path.write_bytes(content.encode("utf-8"))
