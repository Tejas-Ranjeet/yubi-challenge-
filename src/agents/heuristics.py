"""Heuristic proposers: yield-seeking, duration-targeting, and rebalance-to-target."""

from __future__ import annotations

from decimal import Decimal

from src.compliance.rules import RuleSetConfig
from src.domain.models import BondStatus, Proposal, Rating, RiskProfile, Side
from src.domain.views import BondReadOnlyView, ClientReadOnlyView, MarketReadOnlyView

_DEFAULT_RULE_SET = RuleSetConfig()

_PROFILE_TARGET_DURATION: dict[RiskProfile, Decimal] = {
    RiskProfile.CONSERVATIVE: Decimal("2.0"),
    RiskProfile.MODERATE: Decimal("4.0"),
    RiskProfile.AGGRESSIVE: Decimal("6.0"),
}


def _eligible_active_bonds(
    client_view: ClientReadOnlyView,
    market_view: MarketReadOnlyView,
    rule_set: RuleSetConfig,
) -> list[BondReadOnlyView]:
    allowed = rule_set.profile_allowed_ratings[client_view.risk_profile]
    eligible: list[BondReadOnlyView] = []
    for bond in market_view.bonds.values():
        if (
            bond.status != BondStatus.ACTIVE
            or bond.rating == Rating.D
            or bond.globally_restricted
            or bond.bond_id in client_view.restricted_bonds
            or bond.dirty_price_paise is None
            or bond.dirty_price_paise <= 0
            or bond.remaining_daily_volume <= 0
            or bond.rating not in allowed
        ):
            continue
        eligible.append(bond)
    return eligible


def _buffered_cap(cap_bps: int, soft_buffer_bps: int) -> int:
    """Scale hard cap by (1 - soft_buffer_bps / 10_000) so proposers leave drift headroom."""
    factor = max(0, 10_000 - max(0, soft_buffer_bps))
    return (cap_bps * factor) // 10_000


def _max_safe_buy_qty(
    client_view: ClientReadOnlyView,
    bond: BondReadOnlyView,
    market_view: MarketReadOnlyView,
    target_notional_paise: int,
    fee_bps: int,
    soft_buffer_bps: int,
    liquidity_sizing_days: int | None = None,
) -> int:
    price = bond.dirty_price_paise or 0
    if price <= 0 or client_view.nav_paise <= 0:
        return 0

    max_cash_qty = (client_view.cash_paise * 10_000) // (price * (10_000 + fee_bps))

    iss_cap = _buffered_cap(client_view.max_issuer_weight_bps, soft_buffer_bps)
    iss_val = sum(
        qty * (market_view.bonds[bid].dirty_price_paise or 0)
        for bid, qty in client_view.positions.items()
        if bid in market_view.bonds and market_view.bonds[bid].issuer_id == bond.issuer_id
    )
    iss_room_paise = max(0, (iss_cap * client_view.nav_paise) // 10_000 - iss_val)

    sec_cap = _buffered_cap(client_view.max_sector_weight_bps, soft_buffer_bps)
    sec_val = sum(
        qty * (market_view.bonds[bid].dirty_price_paise or 0)
        for bid, qty in client_view.positions.items()
        if bid in market_view.bonds and market_view.bonds[bid].sector == bond.sector
    )
    sec_room_paise = max(0, (sec_cap * client_view.nav_paise) // 10_000 - sec_val)

    turn_cap = _buffered_cap(client_view.daily_turnover_cap_bps, soft_buffer_bps)
    sod_turn_cap = (turn_cap * client_view.start_of_day_nav_paise) // 10_000
    turn_room = max(0, sod_turn_cap - client_view.daily_turnover_used_paise)

    cap_paise = min(target_notional_paise, iss_room_paise, sec_room_paise, turn_room)
    cap_qty = cap_paise // price
    qty = max(0, min(max_cash_qty, cap_qty, bond.remaining_daily_volume))
    if liquidity_sizing_days is not None and liquidity_sizing_days > 0:
        held_qty = client_view.positions.get(bond.bond_id, 0)
        exit_cap_qty = max(0, liquidity_sizing_days * bond.daily_volume_limit - held_qty)
        qty = min(qty, exit_cap_qty)
    return qty


class YieldSeekingProposer:
    """Proposes allocations toward highest risk-eligible yields within soft-buffered caps."""

    def __init__(
        self,
        seed: int = 0,
        rule_set: RuleSetConfig | None = None,
        soft_buffer_bps: int = 500,
        liquidity_sizing_days: int | None = None,
    ) -> None:
        self._seed = seed
        self._rule_set = rule_set if rule_set is not None else _DEFAULT_RULE_SET
        self._soft_buffer_bps = soft_buffer_bps
        self._liquidity_sizing_days = liquidity_sizing_days

    @property
    def name(self) -> str:
        return "yield_seeking"

    def propose(
        self, client_view: ClientReadOnlyView, market_view: MarketReadOnlyView
    ) -> list[Proposal]:
        if client_view.cash_paise <= client_view.nav_paise // 10:
            return []

        eligible = _eligible_active_bonds(client_view, market_view, self._rule_set)
        eligible.sort(
            key=lambda b: (b.ytm_bps if b.ytm_bps is not None else Decimal("0"), b.bond_id),
            reverse=True,
        )

        target_slice = max(100_000, (client_view.nav_paise * 800) // 10_000)
        proposals: list[Proposal] = []
        start_idx = (market_view.day + self._seed) % max(1, min(4, len(eligible)))
        ordered = eligible[start_idx:] + eligible[:start_idx]

        for idx, bond in enumerate(ordered[:3]):
            slice_cap = target_slice
            if bond.rating in self._rule_set.sub_ig_ratings:
                sub_val = sum(
                    qty * (market_view.bonds[bid].dirty_price_paise or 0)
                    for bid, qty in client_view.positions.items()
                    if bid in market_view.bonds
                    and market_view.bonds[bid].rating in self._rule_set.sub_ig_ratings
                )
                sub_cap = _buffered_cap(client_view.max_sub_ig_weight_bps, self._soft_buffer_bps)
                sub_room = max(0, (sub_cap * client_view.nav_paise) // 10_000 - sub_val)
                slice_cap = min(slice_cap, sub_room)
            if (
                self._rule_set.enable_lowest_bucket_cap
                and bond.rating in self._rule_set.lowest_bucket_ratings
            ):
                low_val = sum(
                    qty * (market_view.bonds[bid].dirty_price_paise or 0)
                    for bid, qty in client_view.positions.items()
                    if bid in market_view.bonds
                    and market_view.bonds[bid].rating in self._rule_set.lowest_bucket_ratings
                )
                low_cap = _buffered_cap(
                    self._rule_set.max_lowest_bucket_weight_bps, self._soft_buffer_bps
                )
                low_room = max(0, (low_cap * client_view.nav_paise) // 10_000 - low_val)
                slice_cap = min(slice_cap, low_room)

            qty = _max_safe_buy_qty(
                client_view,
                bond,
                market_view,
                slice_cap,
                self._rule_set.fee_bps,
                self._soft_buffer_bps,
                self._liquidity_sizing_days,
            )
            if qty > 0:
                proposals.append(
                    Proposal(
                        proposal_id=f"YS_{market_view.day}_{client_view.client_id}_{idx}",
                        agent_name=self.name,
                        client_id=client_view.client_id,
                        bond_id=bond.bond_id,
                        side=Side.BUY,
                        quantity=qty,
                        rationale=f"Yield pick ytm={bond.ytm_bps}bps",
                    )
                )
                if len(proposals) >= 2:
                    break
        return proposals


class DurationTargetingProposer:
    """Targets modified duration bands appropriate for the client's risk profile."""

    def __init__(
        self,
        target_duration_years: Decimal | None = None,
        rule_set: RuleSetConfig | None = None,
        soft_buffer_bps: int = 500,
        liquidity_sizing_days: int | None = None,
    ) -> None:
        self._override_target = target_duration_years
        self._rule_set = rule_set if rule_set is not None else _DEFAULT_RULE_SET
        self._soft_buffer_bps = soft_buffer_bps
        self._liquidity_sizing_days = liquidity_sizing_days

    @property
    def name(self) -> str:
        return "duration_targeting"

    def propose(
        self, client_view: ClientReadOnlyView, market_view: MarketReadOnlyView
    ) -> list[Proposal]:
        target_dur = (
            self._override_target
            if self._override_target is not None
            else _PROFILE_TARGET_DURATION[client_view.risk_profile]
        )

        holdings_val = 0
        weighted_dur = Decimal("0")
        held_candidates: list[tuple[Decimal, str, int]] = []
        for bid, qty in sorted(client_view.positions.items()):
            bond = market_view.bonds.get(bid)
            if bond is None or bond.dirty_price_paise is None or qty <= 0:
                continue
            val = qty * bond.dirty_price_paise
            holdings_val += val
            weighted_dur += Decimal(val) * bond.modified_duration
            held_candidates.append((abs(bond.modified_duration - target_dur), bid, qty))

        port_dur = (weighted_dur / Decimal(holdings_val)) if holdings_val > 0 else Decimal("0")
        if abs(port_dur - target_dur) < Decimal("0.4") and holdings_val > 0:
            return []

        eligible = _eligible_active_bonds(client_view, market_view, self._rule_set)
        ig_eligible = [b for b in eligible if b.rating not in self._rule_set.sub_ig_ratings]
        if not ig_eligible:
            return []

        ig_eligible.sort(
            key=lambda b: (abs(b.modified_duration - target_dur), b.liquidity_cost_bps, b.bond_id)
        )
        proposals: list[Proposal] = []
        best = ig_eligible[0]
        target_slice = max(100_000, (client_view.nav_paise * 700) // 10_000)
        qty = _max_safe_buy_qty(
            client_view,
            best,
            market_view,
            target_slice,
            self._rule_set.fee_bps,
            self._soft_buffer_bps,
            self._liquidity_sizing_days,
        )
        if qty > 0:
            proposals.append(
                Proposal(
                    proposal_id=f"DUR_{market_view.day}_{client_view.client_id}_0",
                    agent_name=self.name,
                    client_id=client_view.client_id,
                    bond_id=best.bond_id,
                    side=Side.BUY,
                    quantity=qty,
                    rationale=f"Align duration {port_dur:.2f} -> {target_dur}",
                )
            )
        elif port_dur > target_dur + Decimal("1.0") and held_candidates:
            held_candidates.sort(reverse=True)
            _, trim_bid, held_qty = held_candidates[0]
            trim_bond = market_view.bonds[trim_bid]
            if trim_bond.status == BondStatus.ACTIVE and trim_bond.remaining_daily_volume > 0:
                sell_qty = min(max(1, held_qty // 4), trim_bond.remaining_daily_volume)
                proposals.append(
                    Proposal(
                        proposal_id=f"DUR_{market_view.day}_{client_view.client_id}_TRIM",
                        agent_name=self.name,
                        client_id=client_view.client_id,
                        bond_id=trim_bid,
                        side=Side.SELL,
                        quantity=sell_qty,
                        rationale="Trim excess duration exposure",
                    )
                )
        return proposals


class RebalanceProposer:
    """Proposes diversified rebalances across sectors/issuers and trims near-cap drift."""

    def __init__(
        self,
        target_cash_bps: int = 1000,
        rule_set: RuleSetConfig | None = None,
        soft_buffer_bps: int = 500,
        liquidity_sizing_days: int | None = None,
    ) -> None:
        self._target_cash_bps = target_cash_bps
        self._rule_set = rule_set if rule_set is not None else _DEFAULT_RULE_SET
        self._soft_buffer_bps = soft_buffer_bps
        self._liquidity_sizing_days = liquidity_sizing_days

    @property
    def name(self) -> str:
        return "rebalance"

    def propose(
        self, client_view: ClientReadOnlyView, market_view: MarketReadOnlyView
    ) -> list[Proposal]:
        if client_view.nav_paise <= 0:
            return []

        proposals: list[Proposal] = []
        issuer_vals: dict[str, int] = {}
        for bid, qty in client_view.positions.items():
            bond = market_view.bonds.get(bid)
            if bond is None or bond.dirty_price_paise is None:
                continue
            issuer_vals[bond.issuer_id] = (
                issuer_vals.get(bond.issuer_id, 0) + qty * bond.dirty_price_paise
            )

        # Proactive trim if any issuer exceeds soft-buffered issuer cap
        soft_iss_cap = _buffered_cap(client_view.max_issuer_weight_bps, self._soft_buffer_bps)
        for bid, qty in sorted(client_view.positions.items()):
            bond = market_view.bonds.get(bid)
            if (
                bond is None
                or bond.status != BondStatus.ACTIVE
                or bond.dirty_price_paise is None
                or bond.remaining_daily_volume <= 0
            ):
                continue
            if issuer_vals[bond.issuer_id] * 10_000 > soft_iss_cap * client_view.nav_paise:
                trim_qty = min(max(1, qty // 5), bond.remaining_daily_volume)
                proposals.append(
                    Proposal(
                        proposal_id=f"REB_TRIM_{market_view.day}_{client_view.client_id}_{bid}",
                        agent_name=self.name,
                        client_id=client_view.client_id,
                        bond_id=bid,
                        side=Side.SELL,
                        quantity=trim_qty,
                        rationale="Proactive issuer concentration trim",
                    )
                )
                break

        target_cash_paise = (client_view.nav_paise * self._target_cash_bps) // 10_000
        if client_view.cash_paise > target_cash_paise + (client_view.nav_paise // 20):
            eligible = [
                b
                for b in _eligible_active_bonds(client_view, market_view, self._rule_set)
                if b.rating not in self._rule_set.sub_ig_ratings
            ]
            eligible.sort(
                key=lambda b: (issuer_vals.get(b.issuer_id, 0), b.liquidity_cost_bps, b.bond_id)
            )
            if eligible:
                pick = eligible[0]
                excess_cash = client_view.cash_paise - target_cash_paise
                qty = _max_safe_buy_qty(
                    client_view,
                    pick,
                    market_view,
                    min(excess_cash // 2, (client_view.nav_paise * 600) // 10_000),
                    self._rule_set.fee_bps,
                    self._soft_buffer_bps,
                    self._liquidity_sizing_days,
                )
                if qty > 0:
                    proposals.append(
                        Proposal(
                            proposal_id=f"REB_BUY_{market_view.day}_{client_view.client_id}",
                            agent_name=self.name,
                            client_id=client_view.client_id,
                            bond_id=pick.bond_id,
                            side=Side.BUY,
                            quantity=qty,
                            rationale="Diversify excess cash across underweight issuer",
                        )
                    )
        return proposals
