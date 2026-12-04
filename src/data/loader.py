"""Pluggable CSV/JSON data loader interface and validator."""

from __future__ import annotations

import csv
import json
from decimal import Decimal
from pathlib import Path
from typing import Protocol

from pydantic import ValidationError

from src.data.schemas import BondInputSchema, ClientInputSchema, ShockInputSchema
from src.domain.exceptions import SchemaValidationError
from src.domain.models import Bond, BondStatus, ClientAccount, MarketShock, Rating
from src.market.pricing import price_bond


class DataLoader(Protocol):
    """Protocol for pluggable external market and client data ingestion."""

    def load_bonds(self, path: Path) -> list[Bond]:
        """Load and schema-validate bonds from CSV or JSON."""
        ...

    def load_clients(self, path: Path) -> list[ClientAccount]:
        """Load and schema-validate clients from CSV or JSON."""
        ...

    def load_shocks(self, path: Path) -> list[MarketShock]:
        """Load and schema-validate scheduled market shocks from CSV or JSON."""
        ...


def _read_records(path: Path) -> list[dict[str, object]]:
    """Read raw list of dicts from .json or .csv, raising SchemaValidationError on malformed I/O."""
    if not path.exists() or not path.is_file():
        raise SchemaValidationError(f"Input file does not exist: {path}")

    suffix = path.suffix.lower()
    try:
        text = path.read_text(encoding="utf-8")
    except (OSError, UnicodeDecodeError) as exc:
        raise SchemaValidationError(f"Failed reading file {path}: {exc}") from exc

    if suffix == ".json":
        try:
            raw = json.loads(text)
        except json.JSONDecodeError as exc:
            raise SchemaValidationError(f"Malformed JSON in {path}: {exc}") from exc
        if not isinstance(raw, list) or not all(isinstance(item, dict) for item in raw):
            raise SchemaValidationError(f"JSON root in {path} must be a list of objects")
        return raw

    if suffix == ".csv":
        try:
            reader = csv.DictReader(text.splitlines())
            if reader.fieldnames is None:
                raise SchemaValidationError(f"CSV file {path} is missing header row")
            rows: list[dict[str, object]] = []
            for row in reader:
                if None in row:
                    raise SchemaValidationError(f"Malformed CSV column count in {path}: {row}")
                cleaned: dict[str, object] = {k: v for k, v in row.items() if k is not None}
                rows.append(cleaned)
            return rows
        except csv.Error as exc:
            raise SchemaValidationError(f"Malformed CSV in {path}: {exc}") from exc

    raise SchemaValidationError(f"Unsupported file extension {suffix!r} for {path}")


class FileDataLoader:
    """Validated CSV and JSON implementation of DataLoader."""

    def load_bonds(self, path: Path) -> list[Bond]:
        """Load and validate bond definitions from CSV or JSON."""
        records = _read_records(path)
        bonds: list[Bond] = []
        seen_ids: set[str] = set()
        for idx, rec in enumerate(records):
            try:
                parsed = BondInputSchema.model_validate(rec)
            except ValidationError as exc:
                raise SchemaValidationError(
                    f"Bond record #{idx} in {path} failed schema validation: {exc}"
                ) from exc
            if parsed.bond_id in seen_ids:
                raise SchemaValidationError(f"Duplicate bond_id {parsed.bond_id!r} in {path}")
            seen_ids.add(parsed.bond_id)

            bond = Bond(
                bond_id=parsed.bond_id,
                issuer_id=parsed.issuer_id,
                sector=parsed.sector,
                rating=parsed.rating,
                coupon_bps=parsed.coupon_bps,
                coupon_freq=parsed.coupon_freq,
                issue_day=parsed.issue_day,
                maturity_day=parsed.maturity_day,
                par_value_paise=parsed.par_value_paise,
                day_count=parsed.day_count,
                is_illiquid=parsed.is_illiquid,
                liquidity_cost_bps=parsed.liquidity_cost_bps,
                daily_volume_limit=parsed.daily_volume_limit,
                clean_price_paise=parsed.par_value_paise,
                accrued_interest_paise=0,
                dirty_price_paise=parsed.par_value_paise,
                ytm_bps=parsed.ytm_bps,
                modified_duration=Decimal("0"),
                status=BondStatus.DEFAULTED if parsed.rating == Rating.D else BondStatus.ACTIVE,
                globally_restricted=parsed.globally_restricted,
            )
            if bond.status == BondStatus.ACTIVE:
                quote = price_bond(bond, parsed.ytm_bps, parsed.issue_day)
                bond.clean_price_paise = quote.clean_price_paise
                bond.accrued_interest_paise = quote.accrued_interest_paise
                bond.dirty_price_paise = quote.dirty_price_paise
                bond.modified_duration = quote.modified_duration
            bonds.append(bond)
        return bonds

    def load_clients(self, path: Path) -> list[ClientAccount]:
        """Load and validate client definitions from CSV or JSON."""
        records = _read_records(path)
        clients: list[ClientAccount] = []
        seen_ids: set[str] = set()
        for idx, rec in enumerate(records):
            try:
                parsed = ClientInputSchema.model_validate(rec)
            except ValidationError as exc:
                raise SchemaValidationError(
                    f"Client record #{idx} in {path} failed schema validation: {exc}"
                ) from exc
            if parsed.client_id in seen_ids:
                raise SchemaValidationError(f"Duplicate client_id {parsed.client_id!r} in {path}")
            seen_ids.add(parsed.client_id)

            clients.append(
                ClientAccount(
                    client_id=parsed.client_id,
                    risk_profile=parsed.risk_profile,
                    max_issuer_weight_bps=parsed.max_issuer_weight_bps,
                    max_sector_weight_bps=parsed.max_sector_weight_bps,
                    max_sub_ig_weight_bps=parsed.max_sub_ig_weight_bps,
                    daily_turnover_cap_bps=parsed.daily_turnover_cap_bps,
                    restricted_bonds=parsed.restricted_bonds,
                    cash_paise=parsed.cash_paise,
                    initial_cash_paise=parsed.cash_paise,
                )
            )
        return clients

    def load_shocks(self, path: Path) -> list[MarketShock]:
        """Load and validate shock definitions from CSV or JSON."""
        records = _read_records(path)
        shocks: list[MarketShock] = []
        for idx, rec in enumerate(records):
            try:
                parsed = ShockInputSchema.model_validate(rec)
            except ValidationError as exc:
                raise SchemaValidationError(
                    f"Shock record #{idx} in {path} failed schema validation: {exc}"
                ) from exc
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
        return shocks
