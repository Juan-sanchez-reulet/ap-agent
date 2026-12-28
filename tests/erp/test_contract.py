"""One contract, two ERPs. The Odoo half runs when ODOO_API_KEY points at a seeded database.

docker compose up -d
ODOO_API_KEY=... uv run python -m scripts.seed_odoo
ODOO_API_KEY=... uv run pytest tests/erp
"""

import os
from collections.abc import Iterator
from decimal import Decimal
from pathlib import Path
from uuid import uuid4

import pytest
from langgraph.checkpoint.memory import InMemorySaver

from apagent.controls import build_draft, run_controls
from apagent.domain import BillDraft, Invoice, TaxLine, VendorType
from apagent.erp import Erp, ErpError, ErpTotalMismatch, FakeErp, OdooErp, VendorPolicy
from apagent.extraction.extractor import ExtractionResult
from apagent.flow import InvoiceFlow, LocalLock, Status
from tests.builders import TODAY, invoice, line, stationery, world

ORIGIN = "apagent:test-"


@pytest.fixture(scope="session")
def odoo() -> OdooErp:
    key = os.environ.get("ODOO_API_KEY")
    if not key:
        pytest.skip("ODOO_API_KEY is not set")
    policies = {
        vendor.tax_id: VendorPolicy(
            vendor_type=vendor.vendor_type,
            requires_po=vendor.requires_po,
            default_account=vendor.default_account or "629",
        )
        for vendor in world().vendors
    }
    url = os.environ.get("ODOO_URL", "http://localhost:8069")
    return OdooErp(url, os.environ.get("ODOO_DB", "apagent"), key, policies)


@pytest.fixture(params=["fake", "odoo"])
def erp(request: pytest.FixtureRequest) -> Iterator[Erp]:
    if request.param == "fake":
        yield FakeErp(world())
        return
    real: OdooErp = request.getfixturevalue("odoo")
    yield real
    drafts = real.call("account.move", "search", domain=[["invoice_origin", "=like", "apagent:%"]])
    if drafts:
        real.call("account.move", "unlink", ids=drafts)


def _draft(erp: Erp, bill: Invoice) -> BillDraft:
    result = run_controls(bill, erp, TODAY)
    assert result.issues == []
    return build_draft(bill, result, ORIGIN + uuid4().hex)


def test_company_and_vendor(erp: Erp) -> None:
    assert erp.company().tax_id == "B46123451"
    vendor = erp.vendor_by_tax_id("ES-B46234563")
    assert vendor is not None
    assert vendor.name == "TecnoHardware Ibérica S.L." and vendor.requires_po
    assert vendor.iban.replace(" ", "") == "ES6600810216700001234567"
    assert erp.vendor_by_tax_id("B00000000") is None
    assert erp.vendor_by_tax_id("") is None


def test_existing_bills(erp: Erp) -> None:
    vendor = erp.vendor_by_tax_id("B46871232")
    assert vendor is not None
    [bill] = erp.bills(vendor.id)
    assert (bill.invoice_number, bill.total, bill.origin) == (
        "PC-2026-0398",
        Decimal("75.02"),
        None,
    )


def test_order_with_a_partial_delivery(erp: Erp) -> None:
    order = erp.purchase_order("p-2026-034 ")
    assert order is not None
    assert [(po.quantity, po.unit_price, po.received, po.billed) for po in order.lines] == [
        (Decimal(10), Decimal(45), Decimal(6), Decimal(0)),
        (Decimal(10), Decimal("19.5"), Decimal(10), Decimal(0)),
    ]
    assert erp.purchase_order("P-0000-000") is None


def test_a_draft_can_be_found_by_its_origin(erp: Erp) -> None:
    draft = _draft(erp, stationery())
    bill_id = erp.create_draft_bill(draft)
    [mine] = [bill for bill in erp.bills(draft.vendor_id) if bill.origin == draft.origin]
    assert (mine.id, mine.invoice_number, mine.total, mine.issue_date) == (
        bill_id,
        draft.invoice_number,
        draft.total,
        draft.issue_date,
    )


def test_an_ordered_unit_is_billed_only_once(erp: Erp) -> None:
    erp.create_draft_bill(_draft(erp, invoice()))
    again = run_controls(invoice(invoice_number="TH-2026-6002"), erp, TODAY)
    assert "QTY_EXCEEDS_RECEIPT" in [issue.code for issue in again.issues]


def _professional() -> Invoice:
    return invoice(
        line("Asesoría laboral", "1", "600.00"),
        invoice_number="LG-26-77",
        issuer_tax_id="48291735S",
        issuer_iban="ES1001822370420201234567",
        po_reference=None,
        irpf_rate=Decimal(15),
        irpf_amount=Decimal("90.00"),
        total=Decimal("636.00"),
    )


def _rent() -> Invoice:
    return invoice(
        line("Alquiler local octubre", "1", "800.00"),
        invoice_number="ALQ-2026-10",
        issuer_tax_id="B03456787",
        issuer_iban="ES5220850101234567891234",
        po_reference=None,
        irpf_rate=Decimal(19),
        irpf_amount=Decimal("152.00"),
        total=Decimal("816.00"),
    )


def _electricity() -> Invoice:
    return invoice(
        line("Energía consumida kWh", "1234", "0.1377"),
        invoice_number="SEL-26-9",
        issuer_tax_id="B98765431",
        issuer_iban="ES6000491500051234567892",
        po_reference=None,
    )


def _two_rates() -> Invoice:
    taxes = [
        TaxLine(base=Decimal("100.00"), rate=Decimal(10), amount=Decimal("10.00")),
        TaxLine(base=Decimal("50.00"), rate=Decimal(21), amount=Decimal("10.50")),
    ]
    return invoice(
        line("Catering reunión", "1", "100.00", "10"),
        line("Alquiler vajilla", "1", "50.00"),
        invoice_number="CT-26-3",
        issuer_tax_id="B46555660",
        issuer_iban="ES3114650100981234567890",
        po_reference=None,
        tax_breakdown=taxes,
        vat_total=Decimal("20.50"),
        total=Decimal("170.50"),
    )


def _untaxed(note: str, **changes: object) -> Invoice:
    return invoice(
        line("Servicio", "1", "300.00", "0"),
        po_reference=None,
        tax_breakdown=[TaxLine(base=Decimal(300), rate=Decimal(0), amount=Decimal(0))],
        vat_total=Decimal("0.00"),
        total=Decimal("300.00"),
        vat_exemption_note=note,
        **changes,
    )


def _exempt() -> Invoice:
    return _untaxed(
        "Exenta art. 20 LIVA",
        invoice_number="AT-26-1",
        issuer_tax_id="B98123458",
        issuer_iban="ES6600190020961234567890",
    )


def _european() -> Invoice:
    return _untaxed(
        "Reverse charge",
        invoice_number="CN-26-1",
        issuer_tax_id="DE123456789",
        issuer_iban="DE89370400440532013000",
    )


def _domestic_reverse_charge() -> Invoice:
    return _untaxed(
        "Inversión del sujeto pasivo",
        invoice_number="LB-26-1",
        issuer_tax_id="B29444338",
        issuer_iban="ES0321001234561234567890",
    )


def _vat_rounded_per_line() -> Invoice:
    """Six lines of 1.12: 6 × 0.24 = 1.44, while 21% of 6.72 is 1.41."""
    return stationery(
        lines=[line(f"Bolígrafo {n}", "1", "1.12") for n in range(6)],
        tax_breakdown=[TaxLine(base=Decimal("6.72"), rate=Decimal(21), amount=Decimal("1.44"))],
        subtotal=Decimal("6.72"),
        vat_total=Decimal("1.44"),
        total=Decimal("8.16"),
    )


@pytest.mark.parametrize(
    "make",
    [
        _vat_rounded_per_line,
        invoice,
        _professional,
        _rent,
        _electricity,
        _two_rates,
        _exempt,
        _european,
        _domestic_reverse_charge,
    ],
)
def test_the_erp_reaches_the_printed_total(erp: Erp, make: object) -> None:
    bill = make()  # type: ignore[operator]
    draft = _draft(erp, bill)
    erp.create_draft_bill(draft)
    [mine] = [found for found in erp.bills(draft.vendor_id) if found.origin == draft.origin]
    assert mine.total == bill.total


def test_whole_flow(erp: Erp, tmp_path: Path) -> None:
    class Reader:
        def extract_from_pdf(self, data: bytes) -> ExtractionResult:
            return ExtractionResult(invoice(), None, None, 1, False, 0.0)

    flow = InvoiceFlow(Reader(), erp, InMemorySaver(), LocalLock(), tmp_path, today=lambda: TODAY)
    first = flow.submit(b"one")
    assert first.status is Status.DRAFTED
    rescan = flow.submit(b"two")
    assert rescan.status is Status.NEEDS_REVIEW
    assert "DUPLICATE_INVOICE" in [issue.code for issue in rescan.issues]


# What only Odoo can get wrong


def test_odoo_keeps_nothing_when_totals_differ(odoo: OdooErp) -> None:
    draft = _draft(odoo, stationery()).model_copy(update={"total": Decimal("60.00")})
    with pytest.raises(ErpTotalMismatch):
        odoo.create_draft_bill(draft)
    assert draft.origin not in [bill.origin for bill in odoo.bills(draft.vendor_id)]


def test_odoo_drafts_are_never_posted(odoo: OdooErp, erp: Erp) -> None:
    bill_id = int(odoo.create_draft_bill(_draft(odoo, stationery())))
    [bill] = odoo.call("account.move", "read", ids=[bill_id], fields=["state"])
    assert bill["state"] == "draft"
    odoo.call("account.move", "unlink", ids=[bill_id])


def test_odoo_vendor_without_a_policy_is_held(odoo: OdooErp) -> None:
    bare = OdooErp(str(odoo._client.base_url), "apagent", os.environ["ODOO_API_KEY"], {})
    codes = [issue.code for issue in run_controls(stationery(), bare, TODAY).issues]
    assert codes == ["PO_MISSING", "ACCOUNT_MISSING"]


def test_odoo_wrong_key_says_so(odoo: OdooErp) -> None:
    with pytest.raises(ErpError, match="API key"):
        OdooErp(str(odoo._client.base_url), "apagent", "wrong", {}).company()


def test_vendor_types_cover_the_world() -> None:
    assert {vendor.vendor_type for vendor in world().vendors} == set(VendorType)
