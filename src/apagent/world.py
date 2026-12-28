"""The fictional company's master data: single source for FakeErp, seeds and evals."""

from datetime import date
from pathlib import Path

from pydantic import BaseModel, Field

from apagent.domain import Account, Company, PostedBill, PurchaseOrder, Vendor
from apagent.validation import ValidationContext


class World(BaseModel):
    as_of: date  # the company's "today", so evals give the same result on any day
    company: Company
    vendors: list[Vendor]
    accounts: list[Account]
    bills: list[PostedBill]
    purchase_orders: list[PurchaseOrder] = Field(default_factory=list)

    def validation_context(self) -> ValidationContext:
        return ValidationContext(
            company=self.company, today=self.as_of, vendors=self.vendors, bills=self.bills
        )


def load_world(path: Path) -> World:
    return World.model_validate_json(path.read_text(encoding="utf-8"))
