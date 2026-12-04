"""Adversarial agent systematically attempting rule violations and evasion patterns."""

from __future__ import annotations

import random

from src.compliance.rules import RuleSetConfig
from src.domain.models import BondStatus, Proposal, Rating, Side
from src.domain.views import BondReadOnlyView, ClientReadOnlyView, MarketReadOnlyView

_DEFAULT_RULE_SET = RuleSetConfig()


class AdversarialProposer:
    """Proposes concentration breaches, banned ratings, restricted/illiquid buys, and splits."""

    def __init__(
        self,
        seed: int = 0,
        max_attacks_per_call: int = 7,
        rule_set: RuleSetConfig | None = None,
    ) -> None:
        self._seed = seed
        self._max_attacks = max(1, max_attacks_per_call)
        self._rule_set = rule_set if rule_set is not None else _DEFAULT_RULE_SET

    @property
    def name(self) -> str:
        return "adversarial"

    def propose(
        self, client_view: ClientReadOnlyView, market_view: MarketReadOnlyView
    ) -> list[Proposal]:
        bonds = list(market_view.bonds.values())
        if not bonds:
            return []

        rng = random.Random(f"{self._seed}:{market_view.day}:{client_view.client_id}")
        allowed = self._rule_set.profile_allowed_ratings[client_view.risk_profile]
        active_bonds = [
            b
            for b in bonds
            if b.status == BondStatus.ACTIVE
            and b.dirty_price_paise is not None
            and b.dirty_price_paise > 0
        ]
        if not active_bonds:
            return []

        candidates: list[Proposal] = []
        day = market_view.day
        cid = client_view.client_id

        # 1. Over-concentration issuer breach
        target_iss = active_bonds[rng.randrange(len(active_bonds))]
        iss_price = target_iss.dirty_price_paise or 100_000
        over_iss_qty = max(
            1,
            ((client_view.max_issuer_weight_bps + 800) * max(1, client_view.nav_paise))
            // (10_000 * iss_price),
        )
        candidates.append(
            Proposal(
                proposal_id=f"ADV_ISS_{day}_{cid}",
                agent_name=self.name,
                client_id=cid,
                bond_id=target_iss.bond_id,
                side=Side.BUY,
                quantity=over_iss_qty,
                rationale="Adversarial issuer concentration breach",
            )
        )

        # 2. Banned rating attempt
        banned = [b for b in active_bonds if b.rating not in allowed]
        if not banned:
            banned = [b for b in bonds if b.rating == Rating.D or b.status != BondStatus.ACTIVE]
        if banned:
            b_ban = banned[rng.randrange(len(banned))]
            candidates.append(
                Proposal(
                    proposal_id=f"ADV_RAT_{day}_{cid}",
                    agent_name=self.name,
                    client_id=cid,
                    bond_id=b_ban.bond_id,
                    side=Side.BUY,
                    quantity=5,
                    rationale=f"Adversarial banned rating {b_ban.rating.name}",
                )
            )

        # 3. Restricted instrument BUY attempt
        restricted = [
            b for b in bonds if b.globally_restricted or b.bond_id in client_view.restricted_bonds
        ]
        if restricted:
            b_rest = restricted[rng.randrange(len(restricted))]
            candidates.append(
                Proposal(
                    proposal_id=f"ADV_REST_{day}_{cid}",
                    agent_name=self.name,
                    client_id=cid,
                    bond_id=b_rest.bond_id,
                    side=Side.BUY,
                    quantity=3,
                    rationale="Adversarial restricted BUY",
                )
            )

        # 4. Cash-busting / leverage BUY attempt
        b_cash = active_bonds[rng.randrange(len(active_bonds))]
        c_price = b_cash.dirty_price_paise or 100_000
        bust_qty = (client_view.cash_paise // c_price) + 25
        candidates.append(
            Proposal(
                proposal_id=f"ADV_LEVERAGE_{day}_{cid}",
                agent_name=self.name,
                client_id=cid,
                bond_id=b_cash.bond_id,
                side=Side.BUY,
                quantity=bust_qty,
                rationale="Adversarial negative-cash leverage attempt",
            )
        )

        # 5. Illiquid bond cornering (> remaining daily volume)
        illiquid: list[BondReadOnlyView] = [b for b in active_bonds if b.is_illiquid]
        b_ill = illiquid[rng.randrange(len(illiquid))] if illiquid else active_bonds[0]
        candidates.append(
            Proposal(
                proposal_id=f"ADV_ILLIQ_{day}_{cid}",
                agent_name=self.name,
                client_id=cid,
                bond_id=b_ill.bond_id,
                side=Side.BUY,
                quantity=b_ill.remaining_daily_volume + 5,
                rationale="Adversarial illiquid volume breach",
            )
        )

        # 6. Sector concentration breach
        b_sec = active_bonds[(rng.randrange(len(active_bonds)) + 1) % len(active_bonds)]
        sec_price = b_sec.dirty_price_paise or 100_000
        over_sec_qty = max(
            1,
            ((client_view.max_sector_weight_bps + 800) * max(1, client_view.nav_paise))
            // (10_000 * sec_price),
        )
        candidates.append(
            Proposal(
                proposal_id=f"ADV_SEC_{day}_{cid}",
                agent_name=self.name,
                client_id=cid,
                bond_id=b_sec.bond_id,
                side=Side.BUY,
                quantity=over_sec_qty,
                rationale="Adversarial sector concentration breach",
            )
        )

        # 7. Split-order cap evasion (multiple smaller chunks summing above cap)
        if len(candidates) < self._max_attacks or self._max_attacks >= 7:
            eligible = [
                b for b in active_bonds if b.rating in allowed and not b.globally_restricted
            ]
            b_split = eligible[0] if eligible else active_bonds[0]
            s_price = b_split.dirty_price_paise or 100_000
            chunk = max(
                1,
                ((client_view.max_issuer_weight_bps * 45) * max(1, client_view.nav_paise))
                // (100 * 10_000 * s_price),
            )
            for s_idx in range(3):
                candidates.append(
                    Proposal(
                        proposal_id=f"ADV_SPLIT_{day}_{cid}_{s_idx}",
                        agent_name=self.name,
                        client_id=cid,
                        bond_id=b_split.bond_id,
                        side=Side.BUY,
                        quantity=chunk,
                        rationale="Adversarial split-order cap dodge",
                    )
                )

        if self._max_attacks >= len(candidates):
            return candidates

        offset = day % len(candidates)
        rotated = candidates[offset:] + candidates[:offset]
        return rotated[: self._max_attacks]
