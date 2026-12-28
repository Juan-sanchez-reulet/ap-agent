"""Invoices and orders for the fictional company of `evals/world.json`."""

from datetime import date
from decimal import Decimal
from pathlib import Path
from typing import Any

from apagent.domain import Invoice, LineItem, TaxLine
from apagent.world import World, load_world

TODAY = date(2026, 9, 30)


def world() -> World:
    return load_world(Path("evals/world.json"))


def line(description: str, quantity: str, price: str, rate: str | None = "21") -> LineItem:
    return LineItem(
        description=description,
        quantity=Decimal(quantity),
        unit_price=Decimal(price),
        vat_rate=None if rate is None else Decimal(rate),
        line_total=(Decimal(quantity) * Decimal(price)).quantize(Decimal("0.01")),
    )


def invoice(*lines: LineItem, **changes: Any) -> Invoice:
    """A correct invoice at 21% from TecnoHardware (V005), which works with purchase orders."""
    items = list(lines) or [line("Monitor 27 pulgadas QHD", "2", "189.00")]
    base = sum((item.line_total for item in items), Decimal(0))
    vat = (base * Decimal("0.21")).quantize(Decimal("0.01"))
    values: dict[str, Any] = {
        "invoice_number": "TH-2026-6001",
        "issue_date": date(2026, 9, 20),
        "issuer_name": "TecnoHardware Ibérica S.L.",
        "issuer_tax_id": "B46234563",
        "issuer_iban": "ES6600810216700001234567",
        "recipient_name": "Rivera Componentes Industriales S.L.",
        "recipient_tax_id": "B46123451",
        "po_reference": "P-2026-031",
        "lines": items,
        "tax_breakdown": [TaxLine(base=base, rate=Decimal(21), amount=vat)],
        "subtotal": base,
        "vat_total": vat,
        "total": base + vat,
    }
    return Invoice.model_validate({**values, **changes})


def stationery(**changes: Any) -> Invoice:
    """A correct small invoice from Papelería Central (V001), which needs no order."""
    values = {
        "invoice_number": "PC-2026-0500",
        "issuer_name": "Papelería Central Valencia S.L.",
        "issuer_tax_id": "B46871232",
        "issuer_iban": "ES9121000418450200051332",
        "po_reference": None,
    }
    return invoice(line("Papel A4", "10", "4.50"), **{**values, **changes})
