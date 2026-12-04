"""Deterministic Cure Engine proposing minimum liquidity-cost forced sells."""

from __future__ import annotations

from collections.abc import Mapping
from decimal import Decimal

from src.compliance.evaluator import evaluate_client_compliance
from src.compliance.rules import RuleSetConfig
from src.domain.models import Bond, BondStatus, ClientAccount, Proposal, Rating, Side
from src.domain.money import compute_fee_paise
from src.ledger.ledger import clone_client_account


def _simulate_sell(
    client: ClientAccount, bond_id: str, qty: int, price: int, fee_bps: int
) -> ClientAccount:
    """Apply a tentative SELL on a cloned client state."""
    sim = clone_client_account(client)
    notional = qty * price
    fee = compute_fee_paise(notional, fee_bps)
    sim.cash_paise += notional - fee
    pos = sim.positions[bond_id]
    if qty >= pos.quantity:
        del sim.positions[bond_id]
    else:
        pos.quantity -= qty
    return sim


def _is_offending_bond(
    bond: Bond,
    client: ClientAccount,
    breached_issuers: tuple[str, ...],
    breached_sectors: tuple[object, ...],
    disallowed_bonds: tuple[str, ...],
    restricted_bonds: tuple[str, ...],
    sub_ig_excess_bps: Decimal,
    lowest_bucket_excess_bps: Decimal,
    rule_set: RuleSetConfig,
) -> bool:
    return (
        bond.bond_id in disallowed_bonds
        or bond.bond_id in restricted_bonds
        or bond.issuer_id in breached_issuers
        or bond.sector in breached_sectors
        or (sub_ig_excess_bps > 0 and bond.rating in rule_set.sub_ig_ratings)
        or (
            rule_set.enable_lowest_bucket_cap
            and lowest_bucket_excess_bps > 0
            and bond.rating in rule_set.lowest_bucket_ratings
        )
    )


class CureEngine:
    """Generates forced-sell proposals ranked by lowest liquidity cost to restore compliance."""

    def generate_cure_proposals(
        self,
        day: int,
        client: ClientAccount,
        bonds: Mapping[str, Bond],
        remaining_bond_volume: Mapping[str, int],
        remaining_turnover_paise: int,
        rule_set: RuleSetConfig,
    ) -> list[Proposal]:
        """Produce ordered sell proposals strictly reducing total violation magnitude."""
        sim_client = clone_client_account(client)
        report = evaluate_client_compliance(sim_client, bonds, rule_set)
        if report.is_compliant:
            return []

        candidates: list[Bond] = []
        for bid, pos in sim_client.positions.items():
            if pos.quantity <= 0:
                continue
            bond = bonds.get(bid)
            if bond is None:
                continue
            if (
                bond.status != BondStatus.ACTIVE
                or bond.rating == Rating.D
                or day >= bond.maturity_day
                or bond.dirty_price_paise is None
                or bond.dirty_price_paise <= 0
            ):
                continue
            if remaining_bond_volume.get(bid, 0) <= 0:
                continue
            if _is_offending_bond(
                bond,
                sim_client,
                report.breached_issuers,
                report.breached_sectors,
                report.disallowed_rating_bonds,
                report.restricted_bonds_held,
                report.sub_ig_excess_bps,
                report.lowest_bucket_excess_bps,
                rule_set,
            ):
                candidates.append(bond)

        # Rank strictly by lowest liquidity_cost_bps, tie-broken deterministically by bond_id
        candidates.sort(key=lambda b: (b.liquidity_cost_bps, b.bond_id))

        proposals: list[Proposal] = []
        rem_turn = remaining_turnover_paise
        for idx, bond in enumerate(candidates):
            cur_report = evaluate_client_compliance(sim_client, bonds, rule_set)
            if cur_report.is_compliant:
                break

            held_qty = sim_client.positions[bond.bond_id].quantity
            vol_cap = remaining_bond_volume.get(bond.bond_id, 0)
            price = bond.dirty_price_paise or 0
            if price <= 0 or vol_cap <= 0:
                continue

            if rule_set.cure_exempt_from_turnover_cap:
                max_qty = min(held_qty, vol_cap)
            else:
                turn_cap_qty = rem_turn // price
                max_qty = min(held_qty, vol_cap, turn_cap_qty)

            if max_qty <= 0:
                continue

            # Must liquidate 100% of disallowed/restricted holdings when possible;
            # for concentration/sub-IG breaches, find smallest qty in [1..max_qty]
            # that resolves the breach or reduces violation maximally without new breaches.
            must_full_exit = (
                bond.bond_id in cur_report.disallowed_rating_bonds
                or bond.bond_id in cur_report.restricted_bonds_held
            )

            chosen_qty = 0
            if must_full_exit:
                for q in range(max_qty, 0, -1):
                    cand = _simulate_sell(sim_client, bond.bond_id, q, price, rule_set.fee_bps)
                    cand_rep = evaluate_client_compliance(cand, bonds, rule_set)
                    if (
                        cand_rep.total_violation_magnitude < cur_report.total_violation_magnitude
                        and not (set(cand_rep.breached_issuers) - set(cur_report.breached_issuers))
                        and not (set(cand_rep.breached_sectors) - set(cur_report.breached_sectors))
                    ):
                        chosen_qty = q
                        break
            else:
                # Binary search minimum sufficient quantity to clear this bond's breaches
                lo, hi = 1, max_qty
                best_clean: int | None = None
                while lo <= hi:
                    mid = (lo + hi) // 2
                    cand = _simulate_sell(sim_client, bond.bond_id, mid, price, rule_set.fee_bps)
                    cand_rep = evaluate_client_compliance(cand, bonds, rule_set)
                    bond_cleared = (
                        bond.issuer_id not in cand_rep.breached_issuers
                        and bond.sector not in cand_rep.breached_sectors
                        and not (
                            cand_rep.sub_ig_excess_bps > 0
                            and bond.rating in rule_set.sub_ig_ratings
                        )
                        and not (
                            rule_set.enable_lowest_bucket_cap
                            and cand_rep.lowest_bucket_excess_bps > 0
                            and bond.rating in rule_set.lowest_bucket_ratings
                        )
                    )
                    if (
                        bond_cleared
                        and cand_rep.total_violation_magnitude
                        < cur_report.total_violation_magnitude
                    ):
                        best_clean = mid
                        hi = mid - 1
                    else:
                        lo = mid + 1

                if best_clean is not None:
                    chosen_qty = best_clean
                else:
                    for q in range(max_qty, 0, -1):
                        cand = _simulate_sell(sim_client, bond.bond_id, q, price, rule_set.fee_bps)
                        cand_rep = evaluate_client_compliance(cand, bonds, rule_set)
                        if (
                            cand_rep.total_violation_magnitude
                            < cur_report.total_violation_magnitude
                            and not (
                                set(cand_rep.breached_issuers) - set(cur_report.breached_issuers)
                            )
                            and not (
                                set(cand_rep.breached_sectors) - set(cur_report.breached_sectors)
                            )
                        ):
                            chosen_qty = q
                            break

            if chosen_qty > 0:
                proposals.append(
                    Proposal(
                        proposal_id=f"CURE_{day}_{sim_client.client_id}_{idx}_{bond.bond_id}",
                        agent_name="cure_engine",
                        client_id=sim_client.client_id,
                        bond_id=bond.bond_id,
                        side=Side.SELL,
                        quantity=chosen_qty,
                        rationale=(
                            f"Cure {cur_report.primary_cause} "
                            f"(liq_cost={bond.liquidity_cost_bps}bps)"
                        ),
                        is_cure=True,
                    )
                )
                sim_client = _simulate_sell(
                    sim_client, bond.bond_id, chosen_qty, price, rule_set.fee_bps
                )
                rem_turn -= chosen_qty * price

        return proposals
