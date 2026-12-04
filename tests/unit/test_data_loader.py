"""Unit tests for external CSV/JSON data loader, schema rejections, and end-to-end execution."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from src.data.loader import FileDataLoader
from src.domain.exceptions import SchemaValidationError
from src.domain.models import ShockType
from src.engine.config import SimulationConfig
from src.engine.orchestrator import Orchestrator
from src.market.simulator import MarketSimulator


def test_valid_json_and_csv_loading(tmp_path: Path) -> None:
    """Valid external JSON bond definitions, CSV clients, and shocks load cleanly."""
    bonds_file = tmp_path / "bonds.json"
    bonds_file.write_text(
        json.dumps(
            [
                {
                    "bond_id": "EXT_B1",
                    "issuer_id": "EXT_ISS1",
                    "sector": "BANKING",
                    "rating": "AAA",
                    "coupon_bps": 725,
                    "coupon_freq": 2,
                    "issue_day": 0,
                    "maturity_day": 504,
                    "par_value_paise": 100000,
                    "day_count": "ACT/365",
                    "is_illiquid": False,
                    "liquidity_cost_bps": 10,
                    "daily_volume_limit": 500,
                    "ytm_bps": "730",
                }
            ]
        ),
        encoding="utf-8",
    )
    clients_file = tmp_path / "clients.csv"
    clients_file.write_text(
        "client_id,risk_profile,max_issuer_weight_bps,max_sector_weight_bps,"
        "max_sub_ig_weight_bps,daily_turnover_cap_bps,cash_paise,restricted_bonds\n"
        "EXT_C1,CONSERVATIVE,1500,3000,0,2500,10000000,\n",
        encoding="utf-8",
    )
    shocks_file = tmp_path / "shocks.json"
    shocks_file.write_text(
        json.dumps(
            [
                {
                    "day": 5,
                    "shock_type": "RATE_SPIKE",
                    "rate_delta_bps": 100,
                    "duration_days": 1,
                }
            ]
        ),
        encoding="utf-8",
    )

    loader = FileDataLoader()
    bonds = loader.load_bonds(bonds_file)
    clients = loader.load_clients(clients_file)
    shocks = loader.load_shocks(shocks_file)

    assert len(bonds) == 1
    assert bonds[0].bond_id == "EXT_B1"
    assert len(clients) == 1
    assert clients[0].client_id == "EXT_C1"
    assert len(shocks) == 1
    assert shocks[0].shock_type == ShockType.RATE_SPIKE

    # External loader bonds run cleanly through MarketSimulator
    sim = MarketSimulator(seed=1, external_bonds=bonds, shocks=shocks, horizon_days=10)
    step = sim.step_day(5)
    assert step.day == 5


def test_external_loader_end_to_end_orchestrator(tmp_path: Path) -> None:
    """External CSV/JSON bonds, clients, and shocks execute end-to-end through Orchestrator."""
    bonds_file = tmp_path / "bonds.json"
    bonds_file.write_text(
        json.dumps(
            [
                {
                    "bond_id": f"EXT_B{i}",
                    "issuer_id": f"ISS_{i}",
                    "sector": sector,
                    "rating": rating,
                    "coupon_bps": 750 + i * 25,
                    "coupon_freq": 2,
                    "issue_day": 0,
                    "maturity_day": 730,
                    "par_value_paise": 100000,
                    "day_count": "ACT/365",
                    "is_illiquid": False,
                    "liquidity_cost_bps": 10,
                    "daily_volume_limit": 500,
                    "ytm_bps": "760",
                }
                for i, (sector, rating) in enumerate(
                    [("BANKING", "AAA"), ("PSU", "AA+"), ("POWER", "AA"), ("INFRA", "A")]
                )
            ]
        ),
        encoding="utf-8",
    )
    clients_file = tmp_path / "clients.csv"
    clients_file.write_text(
        "client_id,risk_profile,max_issuer_weight_bps,max_sector_weight_bps,"
        "max_sub_ig_weight_bps,daily_turnover_cap_bps,cash_paise,restricted_bonds\n"
        "EXT_C1,CONSERVATIVE,2500,5000,0,5000,10000000,EXT_B2\n"
        "EXT_C2,MODERATE,3000,5000,0,5000,10000000,\n",
        encoding="utf-8",
    )

    loader = FileDataLoader()
    ext_bonds = loader.load_bonds(bonds_file)
    ext_clients = loader.load_clients(clients_file)

    cfg = SimulationConfig(seed=11, num_clients=2, num_bonds=4, horizon_days=15)
    res = Orchestrator(cfg, external_bonds=ext_bonds, external_clients=ext_clients).run()

    assert res.gate_allowed_breaches == 0
    assert res.audit_log.verify().valid is True
    assert len(res.decisions) > 0
    assert set(res.final_clients.keys()) == {"EXT_C1", "EXT_C2"}


@pytest.mark.parametrize(
    ("filename", "content", "kind"),
    [
        ("missing.json", None, "bonds"),
        ("bad_ext.yaml", "[]", "bonds"),
        ("syntax.json", "{not_valid_json", "bonds"),
        ("root_dict.json", '{"bond_id": "X"}', "bonds"),
        (
            "dup_bond.json",
            json.dumps(
                [
                    {
                        "bond_id": "DUP",
                        "issuer_id": "I1",
                        "sector": "BANKING",
                        "rating": "AAA",
                        "coupon_bps": 700,
                        "coupon_freq": 2,
                        "issue_day": 0,
                        "maturity_day": 365,
                        "daily_volume_limit": 100,
                        "ytm_bps": "700",
                    },
                    {
                        "bond_id": "DUP",
                        "issuer_id": "I2",
                        "sector": "PSU",
                        "rating": "AA",
                        "coupon_bps": 700,
                        "coupon_freq": 2,
                        "issue_day": 0,
                        "maturity_day": 365,
                        "daily_volume_limit": 100,
                        "ytm_bps": "700",
                    },
                ]
            ),
            "bonds",
        ),
        (
            "neg_coupon.json",
            json.dumps(
                [
                    {
                        "bond_id": "B1",
                        "issuer_id": "I1",
                        "sector": "BANKING",
                        "rating": "AAA",
                        "coupon_bps": -5,
                        "coupon_freq": 2,
                        "issue_day": 0,
                        "maturity_day": 365,
                        "daily_volume_limit": 100,
                        "ytm_bps": "700",
                    }
                ]
            ),
            "bonds",
        ),
        (
            "bad_freq.json",
            json.dumps(
                [
                    {
                        "bond_id": "B1",
                        "issuer_id": "I1",
                        "sector": "BANKING",
                        "rating": "AAA",
                        "coupon_bps": 700,
                        "coupon_freq": 4,
                        "issue_day": 0,
                        "maturity_day": 365,
                        "daily_volume_limit": 100,
                        "ytm_bps": "700",
                    }
                ]
            ),
            "bonds",
        ),
        (
            "bad_dates.json",
            json.dumps(
                [
                    {
                        "bond_id": "B1",
                        "issuer_id": "I1",
                        "sector": "BANKING",
                        "rating": "AAA",
                        "coupon_bps": 700,
                        "coupon_freq": 2,
                        "issue_day": 100,
                        "maturity_day": 50,
                        "daily_volume_limit": 100,
                        "ytm_bps": "700",
                    }
                ]
            ),
            "bonds",
        ),
        (
            "nan_ytm.json",
            json.dumps(
                [
                    {
                        "bond_id": "B1",
                        "issuer_id": "I1",
                        "sector": "BANKING",
                        "rating": "AAA",
                        "coupon_bps": 700,
                        "coupon_freq": 2,
                        "issue_day": 0,
                        "maturity_day": 365,
                        "daily_volume_limit": 100,
                        "ytm_bps": "NaN",
                    }
                ]
            ),
            "bonds",
        ),
        (
            "extra_field.json",
            json.dumps(
                [
                    {
                        "bond_id": "B1",
                        "issuer_id": "I1",
                        "sector": "BANKING",
                        "rating": "AAA",
                        "coupon_bps": 700,
                        "coupon_freq": 2,
                        "issue_day": 0,
                        "maturity_day": 365,
                        "daily_volume_limit": 100,
                        "ytm_bps": "700",
                        "unexpected": 1,
                    }
                ]
            ),
            "bonds",
        ),
        (
            "bad_rating.json",
            json.dumps(
                [
                    {
                        "bond_id": "B1",
                        "issuer_id": "I1",
                        "sector": "BANKING",
                        "rating": "ZZZ",
                        "coupon_bps": 700,
                        "coupon_freq": 2,
                        "issue_day": 0,
                        "maturity_day": 365,
                        "daily_volume_limit": 100,
                        "ytm_bps": "700",
                    }
                ]
            ),
            "bonds",
        ),
        ("empty_csv.csv", "", "clients"),
        ("bad_cols.csv", "client_id,risk_profile\nC1,CONSERVATIVE,EXTRA\n", "clients"),
        (
            "dup_client.csv",
            (
                "client_id,risk_profile,max_issuer_weight_bps,max_sector_weight_bps,"
                "daily_turnover_cap_bps,cash_paise\n"
                "C1,CONSERVATIVE,1500,3000,2500,10000\n"
                "C1,MODERATE,1500,3000,2500,10000\n"
            ),
            "clients",
        ),
        (
            "neg_cash.csv",
            (
                "client_id,risk_profile,max_issuer_weight_bps,max_sector_weight_bps,"
                "daily_turnover_cap_bps,cash_paise\n"
                "C1,CONSERVATIVE,1500,3000,2500,-1\n"
            ),
            "clients",
        ),
        (
            "cap_over_100.csv",
            (
                "client_id,risk_profile,max_issuer_weight_bps,max_sector_weight_bps,"
                "daily_turnover_cap_bps,cash_paise\n"
                "C1,CONSERVATIVE,10001,3000,2500,10000\n"
            ),
            "clients",
        ),
        ("bad_shock.json", json.dumps([{"day": -1, "shock_type": "RATE_SPIKE"}]), "shocks"),
    ],
)
def test_every_loader_rejection_type(
    tmp_path: Path, filename: str, content: str | None, kind: str
) -> None:
    """Every malformed input category raises explicit SchemaValidationError."""
    target = tmp_path / filename
    if content is not None:
        target.write_text(content, encoding="utf-8")

    loader = FileDataLoader()
    with pytest.raises(SchemaValidationError):
        if kind == "bonds":
            loader.load_bonds(target)
        elif kind == "clients":
            loader.load_clients(target)
        else:
            loader.load_shocks(target)


def test_default_config_schedules_all_shock_types() -> None:
    """Confirm configs/default.json schedules at least one of each ShockType."""
    cfg_path = Path(__file__).resolve().parents[2] / "configs" / "default.json"
    raw = json.loads(cfg_path.read_text(encoding="utf-8"))
    shock_types = {ShockType(item["shock_type"]) for item in raw["shocks"]}
    assert ShockType.RATE_SPIKE in shock_types
    assert ShockType.SECTOR_CREDIT_EVENT in shock_types
    assert ShockType.LIQUIDITY_FREEZE in shock_types
