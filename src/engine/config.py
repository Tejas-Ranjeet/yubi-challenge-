"""Simulation configuration and deterministic client generator."""

from __future__ import annotations

import json
import random
from dataclasses import dataclass, field
from pathlib import Path

from src.compliance.rules import RuleSetConfig
from src.data.schemas import ShockInputSchema
from src.domain.exceptions import SchemaValidationError
from src.domain.models import ClientAccount, MarketShock, RiskProfile, Sector, ShockType

DEFAULT_SHOCKS: tuple[MarketShock, ...] = (
    MarketShock(day=120, shock_type=ShockType.RATE_SPIKE, rate_delta_bps=125, duration_days=1),
    MarketShock(
        day=240,
        shock_type=ShockType.SECTOR_CREDIT_EVENT,
        sector=Sector.NBFC,
        downgrade_notches=2,
        duration_days=5,
    ),
    MarketShock(
        day=360,
        shock_type=ShockType.LIQUIDITY_FREEZE,
        sector=Sector.POWER,
        liquidity_multiplier_bps=0,
        duration_days=3,
    ),
)


@dataclass(frozen=True)
class SimulationConfig:
    """Complete deterministic configuration for a portfolio management run."""

    seed: int = 42
    num_clients: int = 50
    num_bonds: int = 50
    horizon_days: int = 504
    enable_adversarial_agent: bool = True
    adversarial_attacks_per_client_day: int = 2
    proposer_soft_buffer_bps: int = 500
    enable_liquidity_sizing: bool = True
    liquidity_sizing_days: int = 3
    override_max_issuer_bps: int | None = None
    override_max_sector_bps: int | None = None
    enable_llm_agent: bool = False
    rule_set: RuleSetConfig = field(
        default_factory=lambda: RuleSetConfig(
            enable_lowest_bucket_cap=True,
            max_lowest_bucket_weight_bps=200,
        )
    )
    shocks: tuple[MarketShock, ...] = DEFAULT_SHOCKS

    @classmethod
    def from_json(cls, path: Path) -> SimulationConfig:
        """Load and validate SimulationConfig from JSON (e.g. configs/default.json)."""
        if not path.exists():
            raise SchemaValidationError(f"Config file not found: {path}")
        raw = json.loads(path.read_text(encoding="utf-8"))
        rs_raw = raw.get("rule_set", {})
        rule_set = RuleSetConfig(
            rule_set_version=str(rs_raw.get("rule_set_version", "v1.0.0")),
            fee_bps=int(rs_raw.get("fee_bps", 5)),
            cure_deadline_offset_days=int(rs_raw.get("cure_deadline_offset_days", 1)),
            cure_exempt_from_turnover_cap=bool(rs_raw.get("cure_exempt_from_turnover_cap", False)),
            enable_lowest_bucket_cap=bool(rs_raw.get("enable_lowest_bucket_cap", True)),
            max_lowest_bucket_weight_bps=int(rs_raw.get("max_lowest_bucket_weight_bps", 200)),
        )
        shocks: list[MarketShock] = []
        for item in raw.get("shocks", []):
            parsed = ShockInputSchema.model_validate(item)
            shocks.append(
                MarketShock(
                    day=parsed.day,
                    shock_type=parsed.shock_type,
                    sector=parsed.sector,
                    rate_delta_bps=parsed.rate_delta_bps,
                    downgrade_notches=parsed.downgrade_notches,
                    liquidity_multiplier_bps=parsed.liquidity_multiplier_bps,
                    duration_days=parsed.duration_days,
                )
            )
        return cls(
            seed=int(raw.get("seed", 42)),
            num_clients=int(raw.get("num_clients", 50)),
            num_bonds=int(raw.get("num_bonds", 50)),
            horizon_days=int(raw.get("horizon_days", 504)),
            enable_adversarial_agent=bool(raw.get("enable_adversarial_agent", True)),
            adversarial_attacks_per_client_day=int(
                raw.get("adversarial_attacks_per_client_day", 2)
            ),
            proposer_soft_buffer_bps=int(raw.get("proposer_soft_buffer_bps", 500)),
            enable_liquidity_sizing=bool(raw.get("enable_liquidity_sizing", True)),
            liquidity_sizing_days=int(raw.get("liquidity_sizing_days", 3)),
            enable_llm_agent=bool(raw.get("enable_llm_agent", False)),
            rule_set=rule_set,
            shocks=tuple(shocks) if shocks else DEFAULT_SHOCKS,
        )


def generate_clients(seed: int, num_clients: int, bond_ids: list[str]) -> list[ClientAccount]:
    """Deterministically generate synthetic Yubi Wealth client accounts from seed."""
    if num_clients < 0:
        raise ValueError(f"num_clients must be non-negative, got {num_clients}")
    if num_clients == 0:
        return []

    rng = random.Random(seed + 10_007)
    profiles = (
        RiskProfile.CONSERVATIVE,
        RiskProfile.CONSERVATIVE,
        RiskProfile.CONSERVATIVE,
        RiskProfile.MODERATE,
        RiskProfile.MODERATE,
        RiskProfile.MODERATE,
        RiskProfile.MODERATE,
        RiskProfile.AGGRESSIVE,
        RiskProfile.AGGRESSIVE,
        RiskProfile.AGGRESSIVE,
    )

    clients: list[ClientAccount] = []
    sorted_bonds = sorted(bond_ids)
    for idx in range(num_clients):
        profile = profiles[idx % len(profiles)]
        if profile == RiskProfile.CONSERVATIVE:
            max_iss = rng.choice((1200, 1500, 1800))
            max_sec = rng.choice((2500, 3000, 3500))
            max_sub_ig = 0
            turnover = rng.choice((2000, 2500, 3000))
        elif profile == RiskProfile.MODERATE:
            max_iss = rng.choice((1500, 2000, 2200))
            max_sec = rng.choice((3000, 3500, 4000))
            max_sub_ig = 0
            turnover = rng.choice((2500, 3500, 4000))
        else:
            max_iss = rng.choice((2000, 2500))
            max_sec = rng.choice((3500, 4000, 4500))
            max_sub_ig = rng.choice((1000, 1500))
            turnover = rng.choice((3500, 4500, 5000))

        # Starting cash INR 25L to 1Cr (250M to 1B paise = 2,500 to 10,000 par units)
        cash_paise = rng.randint(25, 100) * 10_000_000
        restricted: frozenset[str] = (
            frozenset(rng.sample(sorted_bonds, k=min(2, len(sorted_bonds))))
            if sorted_bonds
            else frozenset()
        )
        clients.append(
            ClientAccount(
                client_id=f"CLIENT_{idx + 1:03d}",
                risk_profile=profile,
                max_issuer_weight_bps=max_iss,
                max_sector_weight_bps=max_sec,
                max_sub_ig_weight_bps=max_sub_ig,
                daily_turnover_cap_bps=turnover,
                restricted_bonds=restricted,
                cash_paise=cash_paise,
                initial_cash_paise=cash_paise,
            )
        )
    return clients
