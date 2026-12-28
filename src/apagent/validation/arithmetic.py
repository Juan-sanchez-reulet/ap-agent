"""Arithmetic consistency checks. Pure functions: no LLM, no I/O."""

from decimal import Decimal

from apagent.domain import Invoice, Issue, Severity, TaxLine, to_money
from apagent.validation import codes

TOLERANCE = Decimal("0.01")


def _differs(expected: Decimal, found: Decimal) -> bool:
    return abs(expected - found) > TOLERANCE


def _issue(code: str, field: str, message: str, expected: Decimal, found: Decimal) -> Issue:
    return Issue(
        code=code,
        severity=Severity.BLOCKER,
        field=field,
        message=message,
        evidence={"expected": str(to_money(expected)), "found": str(to_money(found))},
    )


def _net_amount(invoice: Invoice) -> Decimal | None:
    """The printed subtotal or, when it is not printed, the one implied by the document."""
    if invoice.subtotal is not None:
        return invoice.subtotal
    if invoice.tax_breakdown:
        return sum((tax.base for tax in invoice.tax_breakdown), Decimal(0))
    if invoice.lines:
        return sum((line.line_total for line in invoice.lines), Decimal(0))
    return None


def _vat_amount(invoice: Invoice) -> Decimal | None:
    if invoice.vat_total is not None:
        return invoice.vat_total
    if invoice.tax_breakdown:
        return sum((tax.amount for tax in invoice.tax_breakdown), Decimal(0))
    return Decimal(0) if invoice.vat_exemption_note is not None else None


def check_line_totals(invoice: Invoice) -> list[Issue]:
    issues: list[Issue] = []
    for index, line in enumerate(invoice.lines):
        expected = to_money(line.quantity * line.unit_price * (100 - line.discount_pct) / 100)
        if _differs(expected, line.line_total):
            issues.append(
                _issue(
                    codes.LINE_TOTAL_MISMATCH,
                    f"lines[{index}].line_total",
                    f"Line {index + 1}: {line.quantity} x {line.unit_price} should be "
                    f"{expected}, invoice says {line.line_total}",
                    expected,
                    line.line_total,
                )
            )
    return issues


def check_subtotal(invoice: Invoice) -> list[Issue]:
    net = _net_amount(invoice)
    if net is None:  # no subtotal, bases or lines: reported as MISSING_FIELD
        return []
    issues: list[Issue] = []
    if invoice.lines:
        lines_sum = sum((line.line_total for line in invoice.lines), Decimal(0))
        if _differs(lines_sum, net):
            issues.append(
                _issue(
                    codes.SUBTOTAL_MISMATCH,
                    "subtotal",
                    f"Sum of lines is {lines_sum}, subtotal says {net}",
                    lines_sum,
                    net,
                )
            )
    if invoice.tax_breakdown:
        bases_sum = sum((tax.base for tax in invoice.tax_breakdown), Decimal(0))
        if _differs(bases_sum, net):
            issues.append(
                _issue(
                    codes.SUBTOTAL_MISMATCH,
                    "tax_breakdown",
                    f"Sum of tax bases is {bases_sum}, subtotal says {net}",
                    bases_sum,
                    net,
                )
            )
    return issues


def _vat_rounded_per_line(invoice: Invoice, tax: TaxLine) -> Decimal | None:
    """VAT for a rate when the issuer rounds every line, or None if lines don't add up to it."""
    single_rate = len(invoice.tax_breakdown) == 1
    lines = [
        line
        for line in invoice.lines
        if line.vat_rate == tax.rate or (line.vat_rate is None and single_rate)
    ]
    if _differs(sum((line.line_total for line in lines), Decimal(0)), tax.base):
        return None
    return sum((to_money(line.line_total * tax.rate / 100) for line in lines), Decimal(0))


def check_vat(invoice: Invoice) -> list[Issue]:
    issues: list[Issue] = []
    for index, tax in enumerate(invoice.tax_breakdown):
        expected = to_money(tax.base * tax.rate / 100)
        per_line = _vat_rounded_per_line(invoice, tax)
        if _differs(expected, tax.amount) and (per_line is None or _differs(per_line, tax.amount)):
            issues.append(
                _issue(
                    codes.VAT_AMOUNT_MISMATCH,
                    f"tax_breakdown[{index}].amount",
                    f"{tax.rate}% of {tax.base} is {expected}, invoice says {tax.amount}",
                    expected,
                    tax.amount,
                )
            )
    if invoice.vat_total is not None and invoice.tax_breakdown:
        amounts_sum = sum((tax.amount for tax in invoice.tax_breakdown), Decimal(0))
        if _differs(amounts_sum, invoice.vat_total):
            issues.append(
                _issue(
                    codes.VAT_AMOUNT_MISMATCH,
                    "vat_total",
                    f"Sum of VAT amounts is {amounts_sum}, VAT total says {invoice.vat_total}",
                    amounts_sum,
                    invoice.vat_total,
                )
            )
    return issues


def check_irpf(invoice: Invoice) -> list[Issue]:
    rate, amount = invoice.irpf_rate or Decimal(0), invoice.irpf_amount or Decimal(0)
    if bool(rate) != bool(amount):
        field = "irpf_amount" if rate else "irpf_rate"
        return [
            Issue(
                code=codes.MISSING_FIELD,
                severity=Severity.BLOCKER,
                field=field,
                message=f"Withholding cannot be checked: '{field}' is missing",
            )
        ]
    net = _net_amount(invoice)
    if net is None:
        return []
    expected = to_money(net * rate / 100)
    if _differs(expected, amount):
        return [
            _issue(
                codes.IRPF_AMOUNT_MISMATCH,
                "irpf_amount",
                f"{rate}% IRPF of {net} is {expected}, invoice says {amount}",
                expected,
                amount,
            )
        ]
    return []


def check_total(invoice: Invoice) -> list[Issue]:
    net, vat = _net_amount(invoice), _vat_amount(invoice)
    if invoice.total is None or net is None or vat is None:  # reported as MISSING_FIELD
        return []
    expected = net + vat - (invoice.irpf_amount or Decimal(0))
    if _differs(expected, invoice.total):
        return [
            _issue(
                codes.TOTAL_MISMATCH,
                "total",
                f"Subtotal + VAT - IRPF is {expected}, total says {invoice.total}",
                expected,
                invoice.total,
            )
        ]
    return []


def check_arithmetic(invoice: Invoice) -> list[Issue]:
    return [
        *check_line_totals(invoice),
        *check_subtotal(invoice),
        *check_vat(invoice),
        *check_irpf(invoice),
        *check_total(invoice),
    ]
