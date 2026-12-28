"""VAT rate, exemption, currency and date plausibility checks. Pure functions."""

from datetime import date, timedelta
from decimal import Decimal

from apagent.domain import Invoice, Issue, Severity
from apagent.validation import codes

SPANISH_VAT_RATES = frozenset({Decimal(21), Decimal(10), Decimal(4), Decimal(0)})
SUPPORTED_CURRENCY = "EUR"
MAX_AGE = timedelta(days=365)


def check_vat_rates(invoice: Invoice) -> list[Issue]:
    return [
        Issue(
            code=codes.INVALID_VAT_RATE,
            severity=Severity.BLOCKER,
            field=f"tax_breakdown[{index}].rate",
            message=f"{tax.rate}% is not a Spanish VAT rate",
            evidence={"found": str(tax.rate)},
        )
        for index, tax in enumerate(invoice.tax_breakdown)
        if tax.rate not in SPANISH_VAT_RATES
    ]


def check_exemption(invoice: Invoice) -> list[Issue]:
    """An invoice without VAT must say why (exemption or reverse charge)."""
    charges_no_vat = any(tax.rate == 0 for tax in invoice.tax_breakdown) or (
        not invoice.tax_breakdown and invoice.vat_total == 0
    )
    if not charges_no_vat or invoice.vat_exemption_note:
        return []
    return [
        Issue(
            code=codes.VAT_EXEMPTION_UNJUSTIFIED,
            severity=Severity.WARNING,
            field="vat_exemption_note",
            message="No VAT is charged and the invoice does not state the legal reason",
        )
    ]


def check_currency(invoice: Invoice) -> list[Issue]:
    if invoice.currency is None:
        return [
            Issue(
                code=codes.MISSING_FIELD,
                severity=Severity.WARNING,
                field="currency",
                message="The invoice does not state its currency",
            )
        ]
    if invoice.currency != SUPPORTED_CURRENCY:
        return [
            Issue(
                code=codes.UNSUPPORTED_CURRENCY,
                severity=Severity.BLOCKER,
                field="currency",
                message=f"Invoice is in {invoice.currency}, only {SUPPORTED_CURRENCY} is supported",
                evidence={"expected": SUPPORTED_CURRENCY, "found": invoice.currency},
            )
        ]
    return []


def check_issue_date(invoice: Invoice, today: date) -> list[Issue]:
    if invoice.issue_date is None:  # already reported as MISSING_FIELD
        return []
    if today - MAX_AGE <= invoice.issue_date <= today:
        return []
    return [
        Issue(
            code=codes.DATE_OUT_OF_RANGE,
            severity=Severity.WARNING,
            field="issue_date",
            message=f"Issue date {invoice.issue_date} is in the future or over a year old",
            evidence={"found": invoice.issue_date.isoformat(), "today": today.isoformat()},
        )
    ]


def check_fiscal(invoice: Invoice, today: date) -> list[Issue]:
    return [
        *check_vat_rates(invoice),
        *check_exemption(invoice),
        *check_currency(invoice),
        *check_issue_date(invoice, today),
    ]
