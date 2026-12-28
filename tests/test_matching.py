from decimal import Decimal

import pytest

from apagent.domain import Invoice, PurchaseOrder, Vendor
from apagent.matching import match_purchase_order
from tests.builders import invoice, line, world

VENDORS = {vendor.id: vendor for vendor in world().vendors}
ORDERS = {order.reference: order for order in world().purchase_orders}


def _match(
    bill: Invoice, order: PurchaseOrder | None, vendor: Vendor = VENDORS["V005"]
) -> list[str]:
    return [issue.code for issue in match_purchase_order(bill, vendor, order).issues]


def test_an_invoice_that_follows_the_order_passes() -> None:
    result = match_purchase_order(invoice(), VENDORS["V005"], ORDERS["P-2026-031"])
    assert result.issues == []
    assert result.po_line_ids == {0: "P-2026-031/1"}


def test_partial_delivery_invoiced_up_to_what_arrived_passes() -> None:
    bill = invoice(line("Teclado mecánico USB", "6", "45.00"), po_reference="P-2026-034")
    assert _match(bill, ORDERS["P-2026-034"]) == []


def test_order_is_required_only_from_vendors_that_work_with_orders() -> None:
    bill = invoice(po_reference=None)
    assert _match(bill, None) == ["PO_MISSING"]
    assert _match(bill, None, VENDORS["V001"]) == []


def test_unknown_order_or_another_vendors_order() -> None:
    assert _match(invoice(po_reference="P-9"), None) == ["PO_NOT_FOUND"]
    assert _match(invoice(), ORDERS["P-2026-031"], VENDORS["V001"]) == ["PO_NOT_FOUND"]


@pytest.mark.parametrize(
    ("price", "expected"),
    [("189.00", []), ("192.78", []), ("192.79", ["PRICE_MISMATCH"]), ("150.00", [])],
)
def test_price_tolerance_is_two_percent_upwards(price: str, expected: list[str]) -> None:
    bill = invoice(line("Monitor 27 pulgadas QHD", "2", price))
    assert _match(bill, ORDERS["P-2026-031"]) == expected


def test_a_discount_that_was_not_applied_is_caught_by_the_line_total() -> None:
    cheap = line("Monitor 27 pulgadas QHD", "2", "189.00")
    charged = cheap.model_copy(update={"line_total": Decimal("420.00")})
    assert _match(invoice(charged), ORDERS["P-2026-031"]) == ["PRICE_MISMATCH"]


def test_more_than_received_even_when_split_over_two_lines() -> None:
    half = line("Teclado mecánico USB", "4", "45.00")
    bill = invoice(half, half, po_reference="P-2026-034")
    assert _match(bill, ORDERS["P-2026-034"]) == ["QTY_EXCEEDS_RECEIPT"]


def test_what_was_already_billed_cannot_be_billed_again() -> None:
    order = ORDERS["P-2026-031"].model_copy(deep=True)
    order.lines[0].billed = Decimal(2)
    assert _match(invoice(), order) == ["QTY_EXCEEDS_RECEIPT"]


def test_lines_that_were_never_ordered_or_are_ambiguous() -> None:
    extra = invoice(line("Monitor 27 pulgadas QHD", "2", "189.00"), line("Portes", "1", "20"))
    assert _match(extra, ORDERS["P-2026-031"]) == ["NOT_ORDERED"]
    twin = ORDERS["P-2026-031"].model_copy(deep=True)
    twin.lines.append(twin.lines[0].model_copy(update={"id": "other"}))
    assert "NOT_ORDERED" in _match(invoice(), twin)
