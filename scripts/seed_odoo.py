"""Load `evals/world.json` into an empty Odoo 19 database, for the contract tests and demos.

Usage: ODOO_API_KEY=... uv run python -m scripts.seed_odoo
Needs the modules account, purchase, stock and l10n_es (docs/spikes/2026-09-odoo-json2.md).
"""

import os
from pathlib import Path

from apagent.domain import VendorType
from apagent.erp import OdooErp
from apagent.world import load_world


def main() -> None:
    world = load_world(Path("evals/world.json"))
    odoo = OdooErp(
        os.environ.get("ODOO_URL", "http://localhost:8069"),
        os.environ.get("ODOO_DB", "apagent"),
        os.environ["ODOO_API_KEY"],
        policies={},
    )
    if odoo.vendor_by_tax_id(world.vendors[0].tax_id) is not None:
        raise SystemExit("This database is already seeded")

    [company] = odoo.call("res.company", "search_read", domain=[], fields=["id"])
    odoo.call(
        "res.company",
        "write",
        ids=[company["id"]],
        vals={"name": world.company.name, "vat": f"ES{world.company.tax_id}"},
    )
    countries = {
        row["code"]: row["id"]
        for row in odoo.call(
            "res.country", "search_read", domain=[["code", "in", ["ES", "DE"]]], fields=["code"]
        )
    }
    partners: dict[str, int] = {}
    for vendor in world.vendors:
        foreign = vendor.vendor_type is VendorType.EU_COMPANY
        [partners[vendor.id]] = odoo.call(
            "res.partner",
            "create",
            vals_list=[
                {
                    "name": vendor.name,
                    "vat": vendor.tax_id if foreign else f"ES{vendor.tax_id}",
                    "is_company": vendor.vendor_type is not VendorType.PROFESSIONAL,
                    "street": vendor.address,
                    "country_id": countries[vendor.tax_id[:2] if foreign else "ES"],
                    "bank_ids": [[0, 0, {"acc_number": vendor.iban}]],
                }
            ],
            context={"no_vat_validation": True},  # the German vendor's number is made up
        )

    for order in world.purchase_orders:
        lines = []
        for line in order.lines:
            [product] = odoo.call(
                "product.product",
                "create",
                vals_list=[{"name": line.description, "type": "consu", "is_storable": True}],
            )
            values = {
                "product_id": product,
                "name": line.description,
                "product_qty": float(line.quantity),
                "price_unit": float(line.unit_price),
            }
            lines.append([0, 0, values])
        [order_id] = odoo.call(
            "purchase.order",
            "create",
            vals_list=[
                {
                    "name": order.reference,
                    "partner_id": partners[order.vendor_id],
                    "order_line": lines,
                }
            ],
        )
        odoo.call("purchase.order", "button_confirm", ids=[order_id])
        [picking] = odoo.call(
            "stock.picking", "search_read", domain=[["purchase_id", "=", order_id]], fields=["id"]
        )
        moves = odoo.call(
            "stock.move",
            "search_read",
            domain=[["picking_id", "=", picking["id"]]],
            fields=["product_id"],
        )
        received = {line.description: line.received for line in order.lines}
        for move in moves:
            quantity = float(received[move["product_id"][1]])
            odoo.call(
                "stock.move",
                "write",
                ids=[move["id"]],
                vals={"quantity": quantity, "picked": True},
            )
        odoo.call(
            "stock.picking",
            "button_validate",
            ids=[picking["id"]],
            context={"skip_backorder": True},
        )

    for bill in world.bills:
        line = {"name": "Factura anterior", "quantity": 1, "price_unit": float(bill.total)}
        odoo.call(
            "account.move",
            "create",
            vals_list=[
                {
                    "move_type": "in_invoice",
                    "partner_id": partners[bill.vendor_id],
                    "ref": bill.invoice_number,
                    "invoice_date": bill.issue_date and bill.issue_date.isoformat(),
                    "invoice_line_ids": [[0, 0, {**line, "tax_ids": [[6, 0, []]]}]],
                }
            ],
        )
    print(f"Seeded {len(partners)} vendors, {len(world.purchase_orders)} orders")


if __name__ == "__main__":
    main()
