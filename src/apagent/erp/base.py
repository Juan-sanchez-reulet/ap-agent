from decimal import Decimal
from typing import Protocol

from apagent.domain import BillDraft, Company, PostedBill, PurchaseOrder, Vendor


class ErpError(RuntimeError):
    """The ERP could not be reached or refused the request. Safe to try again."""


class ErpRejected(Exception):
    """The ERP will never accept this bill as it is, so a person has to look at it."""


class ErpTotalMismatch(ErpRejected):
    """The ERP added the bill up differently, so nothing was kept."""

    def __init__(self, expected: Decimal, actual: Decimal) -> None:
        super().__init__(f"the ERP computes {actual}, the invoice says {expected}")
        self.expected = expected
        self.actual = actual


class ErpReader(Protocol):
    def company(self) -> Company: ...

    def vendor_by_tax_id(self, tax_id: str) -> Vendor | None: ...

    def bills(self, vendor_id: str) -> list[PostedBill]:
        """Every bill of the vendor that is not cancelled, drafts included."""
        ...

    def purchase_order(self, reference: str) -> PurchaseOrder | None: ...


class ErpWriter(Protocol):
    def create_draft_bill(self, draft: BillDraft) -> str:
        """Create a draft and return its id. All or nothing; never posts it."""
        ...


class Erp(ErpReader, ErpWriter, Protocol): ...
