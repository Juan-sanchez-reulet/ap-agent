"""Every control an invoice must pass, against the ERP's data at this moment."""

from collections import defaultdict
from dataclasses import dataclass, field
from datetime import date
from decimal import Decimal

from apagent.domain import (
    BillDraft,
    BillLine,
    Invoice,
    Issue,
    Severity,
    Vendor,
    VendorType,
    to_money,
)
from apagent.erp.base import ErpReader
from apagent.matching import MatchResult, match_purchase_order
from apagent.validation import ValidationContext, codes, validate_invoice


@dataclass(frozen=True)
class ControlResult:
    issues: list[Issue]
    vendor: Vendor | None = None
    match: MatchResult = field(default_factory=MatchResult)


def line_vat_rates(invoice: Invoice) -> list[Decimal] | None:
    """The VAT rate of every line, or None if it cannot be told from the document."""
    printed = {tax.rate for tax in invoice.tax_breakdown}
    if not printed:
        printed = {Decimal(0)}  # an exempt invoice; the exemption itself is checked elsewhere
    if len(printed) == 1:
        only = next(iter(printed))
        if any(line.vat_rate not in (None, only) for line in invoice.lines):
            return None
        return [only] * len(invoice.lines)

    rates: list[Decimal] = []
    bases: defaultdict[Decimal, Decimal] = defaultdict(Decimal)
    for line in invoice.lines:
        if line.vat_rate is None:
            return None
        rates.append(line.vat_rate)
        bases[line.vat_rate] += line.line_total
    expected: defaultdict[Decimal, Decimal] = defaultdict(Decimal)
    for tax in invoice.tax_breakdown:
        expected[tax.rate] += tax.base
    return rates if dict(bases) == dict(expected) else None


def is_reverse_charge(invoice: Invoice, vendor: Vendor) -> bool:
    if invoice.vat_total:
        return False
    note = (invoice.vat_exemption_note or "").lower()
    return (
        vendor.vendor_type is VendorType.EU_COMPANY
        or "reverse charge" in note
        or "sujeto pasivo" in note
    )


def _registration_issues(invoice: Invoice, vendor: Vendor) -> list[Issue]:
    found: list[tuple[str, str, str]] = []
    if vendor.default_account is None:
        found.append(
            (codes.ACCOUNT_MISSING, "issuer_tax_id", f"No expense account set for {vendor.name}")
        )
    if invoice.total is not None and invoice.total < 0:
        found.append((codes.CREDIT_NOTE, "total", "Credit notes have to be registered by hand"))
    if line_vat_rates(invoice) is None:
        found.append(
            (codes.LINE_VAT_UNKNOWN, "lines", "Cannot tell which VAT rate each line carries")
        )
    return [
        Issue(code=code, severity=Severity.BLOCKER, field=where, message=message)
        for code, where, message in found
    ]


def run_controls(invoice: Invoice, erp: ErpReader, today: date) -> ControlResult:
    vendor = erp.vendor_by_tax_id(invoice.issuer_tax_id) if invoice.issuer_tax_id else None
    context = ValidationContext(
        company=erp.company(),
        today=today,
        vendors=[vendor] if vendor else [],
        bills=erp.bills(vendor.id) if vendor else [],
    )
    issues = validate_invoice(invoice, context)
    if vendor is None:  # already reported; nothing else can be looked up
        return ControlResult(issues)
    order = erp.purchase_order(invoice.po_reference) if invoice.po_reference else None
    match = match_purchase_order(invoice, vendor, order)
    return ControlResult(
        [*issues, *match.issues, *_registration_issues(invoice, vendor)], vendor, match
    )


def build_draft(invoice: Invoice, result: ControlResult, origin: str) -> BillDraft:
    """Turn a checked invoice into a bill. Refuses one that still has a blocker."""
    blockers = [issue.code for issue in result.issues if issue.severity is Severity.BLOCKER]
    rates = line_vat_rates(invoice)
    vendor = result.vendor
    if (
        blockers
        or rates is None
        or vendor is None
        or vendor.default_account is None
        or invoice.invoice_number is None
        or invoice.issue_date is None
        or invoice.total is None
    ):
        raise ValueError(f"invoice is not ready to be registered: {blockers}")
    return BillDraft(
        origin=origin,
        vendor_id=vendor.id,
        vendor_type=vendor.vendor_type,
        invoice_number=invoice.invoice_number,
        issue_date=invoice.issue_date,
        due_date=invoice.due_date,
        lines=[
            BillLine(
                description=line.description,
                quantity=line.quantity,
                unit_price=line.unit_price,
                discount_pct=line.discount_pct,
                line_total=line.line_total,
                vat_rate=rate,
                account_code=vendor.default_account,
                po_line_id=result.match.po_line_ids.get(index),
            )
            for index, (line, rate) in enumerate(zip(invoice.lines, rates, strict=True))
        ],
        tax_breakdown=invoice.tax_breakdown,
        reverse_charge=is_reverse_charge(invoice, vendor),
        withholding_rate=invoice.irpf_rate if invoice.irpf_amount else None,
        total=to_money(invoice.total),
    )
