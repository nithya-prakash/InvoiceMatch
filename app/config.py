"""Typed view of config.toml. Decimal numbers never pass through float."""

import os
import tomllib
from decimal import Decimal
from pathlib import Path

from pydantic import BaseModel

ROOT = Path(__file__).resolve().parent.parent


class Matching(BaseModel):
    name_score: Decimal
    description_score: Decimal
    price_percent: Decimal
    price_line_amount: Decimal
    amount_tolerance: Decimal
    duplicate_days: int


class Confidence(BaseModel):
    minimum: Decimal
    key_fields: list[str]


class Datev(BaseModel):
    consultant: int
    client: int
    accounts: dict[Decimal, int]


class Config(BaseModel):
    buyer_name: str
    max_file_mb: int
    matching: Matching
    confidence: Confidence
    tax_codes: dict[str, Decimal]
    datev: Datev


def load_config(path: Path = ROOT / "config.toml") -> Config:
    return Config.model_validate(tomllib.loads(path.read_text(encoding="utf-8"), parse_float=Decimal))


def secret(name: str) -> str:
    """From the environment or the git-ignored .env file; the value is never logged."""
    path = ROOT / ".env"
    lines = path.read_text(encoding="utf-8").splitlines() if path.exists() else []
    values = dict(line.split("=", 1) for line in lines if "=" in line and not line.startswith("#"))
    value = os.environ.get(name) or values.get(name, "").strip().strip("\"'")
    if not value:
        raise RuntimeError(f"{name} is not set")
    return value
