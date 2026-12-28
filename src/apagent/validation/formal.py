"""Formal checks based on Spanish invoicing requirements. Pure functions."""

from apagent.domain import Company, Invoice, Issue, Severity
from apagent.validation import codes
from apagent.validation.tax_id import is_valid_tax_id, normalize_tax_id

REQUIRED_FIELDS = (
    "invoice_number",
    "issue_date",
    "issuer_name",
    "issuer_tax_id",
    "recipient_tax_id",
    "total",
)


def _is_missing(value: object) -> bool:
    return value is None or (isinstance(value, str) and not value.strip())


def _missing(field: str, message: str) -> Issue:
    return Issue(code=codes.MISSING_FIELD, severity=Severity.BLOCKER, field=field, message=message)


def _charges_no_vat(invoice: Invoice) -> bool:
    """Exempt invoices carry no breakdown; whether the reason is stated is a fiscal check."""
    return invoice.vat_total == 0 or (
        invoice.vat_total is None and invoice.vat_exemption_note is not None
    )


def check_formal(invoice: Invoice, company: Company) -> list[Issue]:
    issues: list[Issue] = []
    for field in REQUIRED_FIELDS:
        if _is_missing(getattr(invoice, field)):
            issues.append(_missing(field, f"Required field '{field}' is missing"))
    if not invoice.lines:
        issues.append(_missing("lines", "The invoice has no line items"))
    if not invoice.tax_breakdown and not _charges_no_vat(invoice):
        issues.append(_missing("tax_breakdown", "VAT breakdown (base, rate, amount) is missing"))

    for field in ("issuer_tax_id", "recipient_tax_id"):
        value = getattr(invoice, field)
        if not _is_missing(value) and not is_valid_tax_id(value):
            issues.append(
                Issue(
                    code=codes.INVALID_TAX_ID,
                    severity=Severity.BLOCKER,
                    field=field,
                    message=f"'{value}' is not a valid tax ID",
                    evidence={"found": value},
                )
            )

    recipient = invoice.recipient_tax_id
    if (
        recipient is not None
        and not _is_missing(recipient)
        and is_valid_tax_id(recipient)
        and normalize_tax_id(recipient) != normalize_tax_id(company.tax_id)
    ):
        issues.append(
            Issue(
                code=codes.WRONG_RECIPIENT,
                severity=Severity.BLOCKER,
                field="recipient_tax_id",
                message=f"Invoice is addressed to {recipient}, not to {company.tax_id}",
                evidence={"expected": company.tax_id, "found": recipient},
            )
        )
    return issues
