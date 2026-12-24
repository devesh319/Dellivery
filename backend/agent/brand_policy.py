"""Resolve configured pilot policies from the brand on a shipment."""

from pathlib import Path
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, TypeAdapter

Action = Literal["reattempt", "address_update", "prepaid", "rto"]
Language = Literal["en", "hi", "hinglish", "ta"]

ALL_ACTIONS = frozenset(("reattempt", "address_update", "prepaid", "rto"))

OPENER_ACTIONS = {
    "CUSTOMER_NOT_REACHABLE": {"reattempt"},
    "ADDRESS_ISSUE": {"address_update"},
    "FUTURE_DELIVERY_REQUESTED": {"reattempt"},
    "CUSTOMER_REFUSED": {"reattempt", "rto"},
    "COD_NOT_READY": {"reattempt", "prepaid"},
}


class BrandPolicy(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    tone: str = Field(min_length=1)
    languages: tuple[Language, ...] = Field(min_length=1)
    allowed_actions: tuple[Action, ...]

    def language_for(self, requested: str) -> str:
        requested = requested.strip().casefold()
        return requested if requested in self.languages else self.languages[0]

    def allows(self, action: str) -> bool:
        return ("address_update" if action == "address" else action) in self.allowed_actions


_config = Path(__file__).resolve().parents[1] / "config" / "brands.json"
BRANDS = {
    name.casefold(): policy
    for name, policy in TypeAdapter(dict[str, BrandPolicy]).validate_json(_config.read_bytes()).items()
}


def brand_policy(brand: str | None) -> BrandPolicy | None:
    return BRANDS.get(brand.strip().casefold()) if brand else None
