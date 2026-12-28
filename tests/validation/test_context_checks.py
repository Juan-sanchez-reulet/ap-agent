"""Checks that need more than the invoice: fiscal rules, vendor master and past bills."""

from datetime import date
from decimal import Decimal

import pytest

from apagent.domain import Company, Invoice, LineItem, PostedBill, TaxLine, Vendor, VendorType
from apagent.validation import ValidationContext, validate_invoice
from apagent.validation.iban import is_valid_iban

IBAN = "ES9121000418450200051332"
OTHER_IBAN = "ES6000491500051234567892"


def _vendor(vendor_type: VendorType = VendorType.COMPANY) -> Vendor:
    return Vendor(
        id="V001",
        name="Papelería Central Valencia S.L.",
        tax_id="B46871232",
        address="Avenida del Puerto 112, 46023 Valencia",
        iban=IBAN,
        vendor_type=vendor_type,
        default_account="629",
    )


def _context(*vendors: Vendor, bills: list[PostedBill] | None = None) -> ValidationContext:
    return ValidationContext(
        company=Company(name="Rivera", tax_id="B46123451", address="Valencia"),
        today=date(2026, 9, 30),
        vendors=list(vendors),
        bills=bills or [],
    )


def _invoice(**overrides: object) -> Invoice:
    data: dict[str, object] = {
        "invoice_number": "PC-2026-0412",
        "issue_date": date(2026, 9, 2),
        "issuer_name": "Papelería Central Valencia S.L.",
        "issuer_tax_id": "B46871232",
        "issuer_iban": IBAN,
        "recipient_tax_id": "B46123451",
        "lines": [
            LineItem(
                description="Paper",
                quantity=Decimal(1),
                unit_price=Decimal(100),
                line_total=Decimal(100),
            )
        ],
        "tax_breakdown": [TaxLine(base=Decimal(100), rate=Decimal(21), amount=Decimal(21))],
        "subtotal": Decimal(100),
        "vat_total": Decimal(21),
        "total": Decimal(121),
    }
    data.update(overrides)
    return Invoice.model_validate(data)


def _codes(invoice: Invoice, context: ValidationContext | None = None) -> list[str]:
    return [issue.code for issue in validate_invoice(invoice, context or _context(_vendor()))]


NO_VAT = {
    "tax_breakdown": [TaxLine(base=Decimal(100), rate=Decimal(0), amount=Decimal(0))],
    "vat_total": Decimal(0),
    "total": Decimal(100),
}


def test_complete_invoice_is_clean() -> None:
    assert _codes(_invoice()) == []


@pytest.mark.parametrize(
    ("overrides", "expected"),
    [
        ({"issuer_iban": OTHER_IBAN}, ["IBAN_CHANGED"]),
        ({"issuer_iban": "ES00"}, ["INVALID_IBAN"]),
        ({"issuer_iban": None}, []),
        ({"issuer_iban": "ES91 2100 0418 4502 0005 1332"}, []),
        ({"currency": "USD"}, ["UNSUPPORTED_CURRENCY"]),
        ({"currency": None}, ["MISSING_FIELD"]),
        ({"issue_date": date(2026, 10, 1)}, ["DATE_OUT_OF_RANGE"]),
        ({"issue_date": date(2025, 9, 29)}, ["DATE_OUT_OF_RANGE"]),
        ({"issue_date": date(2026, 9, 30)}, []),
        (NO_VAT, ["VAT_EXEMPTION_UNJUSTIFIED"]),
        ({**NO_VAT, "vat_exemption_note": "Exenta, art. 20"}, []),
        ({**NO_VAT, "tax_breakdown": []}, ["VAT_EXEMPTION_UNJUSTIFIED"]),
    ],
)
def test_fiscal_and_vendor_checks(overrides: dict[str, object], expected: list[str]) -> None:
    assert _codes(_invoice(**overrides)) == expected


def test_vat_rate_must_exist_in_spain() -> None:
    taxes = [TaxLine(base=Decimal(100), rate=Decimal(19), amount=Decimal(19))]
    invoice = _invoice(tax_breakdown=taxes, vat_total=Decimal(19), total=Decimal(119))
    assert _codes(invoice) == ["INVALID_VAT_RATE"]


def test_unknown_vendor_is_blocked() -> None:
    assert _codes(_invoice(), _context()) == ["UNKNOWN_VENDOR"]


@pytest.mark.parametrize(
    ("vendor_type", "rate", "expected"),
    [
        (VendorType.PROFESSIONAL, 15, []),
        (VendorType.PROFESSIONAL, 7, []),
        (VendorType.PROFESSIONAL, 19, ["IRPF_MISMATCH"]),
        (VendorType.PROFESSIONAL, 0, ["IRPF_MISMATCH"]),
        (VendorType.LANDLORD, 19, []),
        (VendorType.COMPANY, 15, ["IRPF_MISMATCH"]),
    ],
)
def test_withholding_depends_on_vendor_type(
    vendor_type: VendorType, rate: int, expected: list[str]
) -> None:
    invoice = _invoice(
        irpf_rate=Decimal(rate), irpf_amount=Decimal(rate), total=Decimal(121 - rate)
    )
    assert _codes(invoice, _context(_vendor(vendor_type))) == expected


@pytest.mark.parametrize(
    ("number", "issue_date", "total", "vendor_id", "expected"),
    [
        ("pc 2026/0412", date(2026, 9, 2), "121", "V001", ["DUPLICATE_INVOICE"]),
        ("PC-2026-0411", date(2026, 9, 2), "121", "V001", ["POSSIBLE_DUPLICATE"]),
        ("PC-2026-0311", date(2026, 8, 2), "121", "V001", []),  # same monthly fee
        ("PC-2026-0412", date(2026, 9, 2), "121", "V002", []),  # another vendor's numbering
    ],
)
def test_duplicates(
    number: str, issue_date: date, total: str, vendor_id: str, expected: list[str]
) -> None:
    bill = PostedBill(
        vendor_id=vendor_id, invoice_number=number, issue_date=issue_date, total=Decimal(total)
    )
    assert _codes(_invoice(), _context(_vendor(), bills=[bill])) == expected


def test_iban_checksum() -> None:
    assert is_valid_iban("DE89370400440532013000")
    assert not is_valid_iban("DE88370400440532013000")
    assert not is_valid_iban("ES912100041845020005133")
