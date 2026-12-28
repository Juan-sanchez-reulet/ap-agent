"""Checks against the vendor master: identity, bank account and withholding."""

from decimal import Decimal

from apagent.domain import Invoice, Issue, Severity, Vendor, VendorType
from apagent.validation import codes
from apagent.validation.context import ValidationContext
from apagent.validation.iban import is_valid_iban, normalize_iban
from apagent.validation.tax_id import is_valid_tax_id

# 7% is the reduced rate for professionals in their first years of activity.
EXPECTED_IRPF_RATES = {
    VendorType.PROFESSIONAL: frozenset({Decimal(15), Decimal(7)}),
    VendorType.LANDLORD: frozenset({Decimal(19)}),
}
NO_WITHHOLDING = frozenset({Decimal(0)})


def check_iban(invoice: Invoice, vendor: Vendor | None) -> list[Issue]:
    """A missing IBAN is fine: payments go to the vendor master's account, not the PDF's."""
    if invoice.issuer_iban is None:
        return []
    if not is_valid_iban(invoice.issuer_iban):
        return [
            Issue(
                code=codes.INVALID_IBAN,
                severity=Severity.BLOCKER,
                field="issuer_iban",
                message=f"'{invoice.issuer_iban}' is not a valid IBAN",
                evidence={"found": invoice.issuer_iban},
            )
        ]
    on_file = (
        {normalize_iban(iban) for iban in [vendor.iban, *vendor.other_ibans]} if vendor else set()
    )
    if vendor is not None and normalize_iban(invoice.issuer_iban) not in on_file:
        return [
            Issue(
                code=codes.IBAN_CHANGED,
                severity=Severity.BLOCKER,
                field="issuer_iban",
                message=f"IBAN differs from the one on file for {vendor.name}",
                evidence={"expected": vendor.iban, "found": invoice.issuer_iban},
            )
        ]
    return []


def check_withholding(invoice: Invoice, vendor: Vendor) -> list[Issue]:
    expected = EXPECTED_IRPF_RATES.get(vendor.vendor_type, NO_WITHHOLDING)
    found = invoice.irpf_rate or Decimal(0)
    if found in expected:
        return []
    allowed = " or ".join(f"{rate}%" for rate in sorted(expected))
    return [
        Issue(
            code=codes.IRPF_MISMATCH,
            severity=Severity.WARNING,
            field="irpf_rate",
            message=f"Withholding is {found}%, expected {allowed} for {vendor.vendor_type} vendors",
            evidence={"expected": allowed, "found": f"{found}%"},
        )
    ]


def check_vendor(invoice: Invoice, context: ValidationContext) -> list[Issue]:
    vendor = context.vendor_by_tax_id(invoice.issuer_tax_id)
    issues = check_iban(invoice, vendor)
    if vendor is not None:
        return [*issues, *check_withholding(invoice, vendor)]
    # A missing or invalid tax ID is already reported by the formal checks.
    if invoice.issuer_tax_id is not None and is_valid_tax_id(invoice.issuer_tax_id):
        issues.append(
            Issue(
                code=codes.UNKNOWN_VENDOR,
                severity=Severity.BLOCKER,
                field="issuer_tax_id",
                message=f"No vendor on file with tax ID {invoice.issuer_tax_id}",
                evidence={"found": invoice.issuer_tax_id},
            )
        )
    return issues
