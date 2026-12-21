"""Contracts shared by the operator console and polling agent."""

import re
from datetime import date
from typing import Annotated, Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator

Slug = Annotated[str, Field(pattern=r"^[a-z][a-z0-9-]{1,39}$")]
Count = Annotated[int, Field(strict=True, ge=0, le=10**14)]


class Strict(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)


class Profile(Strict):
    code: Slug
    manager: str = Field(
        max_length=128,
        pattern=r"^[a-zA-Z0-9_+%-]+(?:\.[a-zA-Z0-9_+%-]+)*@(?:[a-zA-Z0-9-]+\.)+[a-zA-Z]{2,63}$",
    )
    source: Literal["excel", "json", "http"]
    ai: bool = Field(strict=True)
    warehouse: Slug = "main"
    hub: str = Field(max_length=240, pattern=r"^https://[a-zA-Z0-9.-]+(:[0-9]{1,5})?$")


class Company(Profile):
    name: str = Field(min_length=2, max_length=80)
    plan: Literal["Старт", "Бизнес", "Про", "Свой"]
    fee: int = Field(strict=True, gt=0, le=10**7)
    due: date
    vps: Count
    budget_cents: Count
    usd_rub: int = Field(strict=True, ge=1, le=1000)
    active: bool = Field(strict=True, default=True)

    @field_validator("name")
    @classmethod
    def printable(cls, value: str) -> str:
        if not value.isprintable() or re.search(r"sk-or-|://", value, re.I):
            raise ValueError("Укажите краткое название")
        return value

    @field_validator("due", mode="before")
    @classmethod
    def valid_day(cls, v):
        if not isinstance(v, str) or not re.fullmatch(r"20\d\d-\d\d-\d\d", v):
            raise ValueError
        return v


class Pulse(Strict):
    code: Slug
    at: Count
    disk_free_mb: Count
    mail: Literal["off", "ok", "stale"]
    catalog_ok: bool = Field(strict=True)
    products: Count
    synced: Count
    backup: Count
    sent: Count
    review: Count
    pending: Count
    calls: Count
    cost_micro: Count
    unpriced: Count
    month: str = Field(pattern=r"^20[0-9]{2}-(0[1-9]|1[0-2])$")


class Payment(Strict):
    code: Slug
    period: date
    ref: str = Field(pattern=r"^[A-Za-z0-9_.:-]{4,96}$")
    rub: int = Field(gt=0, le=10**7, strict=True)
