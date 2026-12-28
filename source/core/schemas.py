"""Pydantic schemas for bill extraction and the internal extraction wrapper."""

from typing import Literal

from pydantic import BaseModel, ConfigDict, Field


Provider = Literal["KE", "LESCO", "IESCO"]
ChargeType = Literal[
    "energy",
    "fixed",
    "fpa",
    "quarterly_adjustment",
    "surcharge",
    "meter_rent",
    "subsidy",
    "other",
]
TaxType = Literal[
    "gst",
    "electricity_duty",
    "income_tax",
    "municipal_tax",
    "other_tax",
]


class Charge(BaseModel):
    model_config = ConfigDict(extra="forbid")

    type: ChargeType
    amount: float | int


class Tax(BaseModel):
    model_config = ConfigDict(extra="forbid")

    type: TaxType
    amount: float | int


class HistoryEntry(BaseModel):
    model_config = ConfigDict(extra="forbid")

    month: str
    units: float | int | None = None
    bill_amount: float | int | None = None
    payment: float | int | str | None = None


class Level1Extraction(BaseModel):
    """Exact public Level 1 schema. PII is intentionally not represented."""

    model_config = ConfigDict(extra="forbid")

    provider: Provider
    tariff: str | None = None
    sanctioned_load_kw: float | int | None = None
    bill_month: str | None = None
    reading_date: str | None = None
    issue_date: str | None = None
    due_date: str | None = None
    previous_reading: float | int | None = None
    current_reading: float | int | None = None
    units_consumed: float | int | None = None
    charges: list[Charge] = Field(default_factory=list)
    total_charges: float | int | None = None
    taxes: list[Tax] = Field(default_factory=list)
    total_taxes: float | int | None = None
    current_bill: float | int | None = None
    arrears: float | int | None = None
    payable_within_due_date: float | int | None = None
    payable_after_due_date: float | int | None = None


class ExtractionWrapper(BaseModel):
    """Internal cached wrapper used by checks, Q&A, and the usage chart."""

    model_config = ConfigDict(extra="forbid")

    level1: Level1Extraction
    multiplying_factor: float | int | None = None
    history: list[HistoryEntry] = Field(default_factory=list)
    usage_history: dict[str, float | int] = Field(default_factory=dict)
    is_net_metered: bool | None = None
    net_metering_evidence: str | None = None
    fpa_details: dict[str, float | int | str | None] = Field(default_factory=dict)


# Friendly aliases for callers that may use conventional names.
BillCharge = Charge
BillTax = Tax
Level1 = Level1Extraction
ExtractionResult = ExtractionWrapper
