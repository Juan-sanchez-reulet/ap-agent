from datetime import date

from pydantic import BaseModel, ConfigDict, Field

from apagent.domain import Company, PostedBill, Vendor
from apagent.validation.tax_id import normalize_tax_id


class ValidationContext(BaseModel):
    """Everything a validator may know besides the invoice. Passed in, never fetched."""

    model_config = ConfigDict(frozen=True)

    company: Company
    today: date
    vendors: list[Vendor] = Field(default_factory=list)
    bills: list[PostedBill] = Field(default_factory=list)

    def vendor_by_tax_id(self, tax_id: str | None) -> Vendor | None:
        if tax_id is None:
            return None
        wanted = normalize_tax_id(tax_id)
        return next((v for v in self.vendors if normalize_tax_id(v.tax_id) == wanted), None)
