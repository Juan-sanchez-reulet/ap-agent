"""Duplicate detection against bills already registered in the ERP."""

import re

from apagent.domain import Invoice, Issue, Severity
from apagent.validation import codes
from apagent.validation.context import ValidationContext


def normalize_invoice_number(raw: str) -> str:
    return re.sub(r"[^A-Z0-9]", "", raw.upper())


def check_duplicates(invoice: Invoice, context: ValidationContext) -> list[Issue]:
    vendor = context.vendor_by_tax_id(invoice.issuer_tax_id)
    if vendor is None:  # nothing to compare with; reported as UNKNOWN_VENDOR or INVALID_TAX_ID
        return []
    bills = [bill for bill in context.bills if bill.vendor_id == vendor.id]

    if invoice.invoice_number is not None:
        number = normalize_invoice_number(invoice.invoice_number)
        for bill in bills:
            if normalize_invoice_number(bill.invoice_number) == number:
                return [
                    Issue(
                        code=codes.DUPLICATE_INVOICE,
                        severity=Severity.BLOCKER,
                        field="invoice_number",
                        message=f"{vendor.name} already has a bill {bill.invoice_number}",
                        evidence={"existing": bill.invoice_number, "total": str(bill.total)},
                    )
                ]
    for bill in bills:
        if bill.total == invoice.total and bill.issue_date == invoice.issue_date:
            return [
                Issue(
                    code=codes.POSSIBLE_DUPLICATE,
                    severity=Severity.WARNING,
                    field="total",
                    message=f"Same vendor, date and total as bill {bill.invoice_number}",
                    evidence={"existing": bill.invoice_number, "total": str(bill.total)},
                )
            ]
    return []
