"""Odoo 19 through its JSON-2 API. See docs/spikes/2026-09-odoo-json2.md."""

from collections.abc import Mapping
from datetime import date
from decimal import Decimal
from typing import Any

import httpx
from pydantic import BaseModel

from apagent.domain import (
    CENT,
    BillDraft,
    BillLine,
    Company,
    PostedBill,
    PurchaseOrder,
    PurchaseOrderLine,
    Vendor,
    VendorType,
    to_money,
)
from apagent.erp.base import ErpError, ErpRejected, ErpTotalMismatch
from apagent.validation.tax_id import normalize_tax_id

# Spanish chart of accounts: names of the purchase taxes, without the company prefix.
_TAX = "account_tax_template_p_"
# When the buyer declares the VAT the invoice shows no rate; the general one is assumed.
_REVERSE_CHARGE_RATE = 21


class VendorPolicy(BaseModel):
    """What the company decided about a vendor and Odoo has no field for."""

    vendor_type: VendorType
    requires_po: bool = False
    default_account: str


class OdooErp:
    def __init__(
        self,
        url: str,
        database: str,
        api_key: str,
        policies: Mapping[str, VendorPolicy],
        transport: httpx.BaseTransport | None = None,
    ) -> None:
        self._client = httpx.Client(
            base_url=url,
            headers={
                "Authorization": f"bearer {api_key}",
                "X-Odoo-Database": database,
                "User-Agent": "ap-agent",
            },
            timeout=60,
            transport=transport,
        )
        self._policies = {normalize_tax_id(key): value for key, value in policies.items()}
        self._taxes: dict[str, int] = {}
        self._accounts: dict[str, int] = {}

    def call(self, model: str, method: str, **params: Any) -> Any:
        try:
            response = self._client.post(f"/json/2/{model}/{method}", json=params)
        except httpx.HTTPError as exc:
            raise ErpError(f"Odoo did not answer: {exc!r}") from exc
        if response.is_success:
            return response.json()
        try:
            message = str(response.json()["message"]).strip()
        except (ValueError, KeyError, TypeError):
            message = response.text[:300]
        if response.status_code == 401:
            raise ErpError("Odoo refused the API key; keys expire, so create a new one")
        if response.status_code == 422:  # one of Odoo's own business rules
            raise ErpRejected(message)
        raise ErpError(f"{model}.{method} failed with {response.status_code}: {message}")

    def _read(self, model: str, domain: list[Any], fields: list[str]) -> list[dict[str, Any]]:
        rows: list[dict[str, Any]] = self.call(model, "search_read", domain=domain, fields=fields)
        return rows

    # Reading

    def company(self) -> Company:
        row = self._read("res.company", [], ["name", "vat", "street", "zip", "city"])[0]
        return Company(
            name=row["name"],
            tax_id=normalize_tax_id(row["vat"] or ""),
            address=", ".join(row[key] for key in ("street", "zip", "city") if row[key]),
        )

    def vendor_by_tax_id(self, tax_id: str) -> Vendor | None:
        wanted = normalize_tax_id(tax_id)
        if not wanted:
            return None
        rows = self._read(
            "res.partner",
            [["vat", "in", [wanted, f"ES{wanted}"]], ["parent_id", "=", False]],
            ["name", "contact_address", "bank_ids"],
        )
        if not rows:
            return None
        if len(rows) > 1:
            raise ErpError(f"Odoo has {len(rows)} vendors with tax ID {wanted}; merge them first")
        row = rows[0]
        banks = self._read("res.partner.bank", [["id", "in", row["bank_ids"]]], ["acc_number"])
        ibans = [bank["acc_number"] for bank in banks]
        policy = self._policies.get(wanted)
        return Vendor(
            id=str(row["id"]),
            name=row["name"],
            tax_id=wanted,
            address=" ".join((row["contact_address"] or "").split()),
            iban=ibans[0] if ibans else "",
            other_ibans=ibans[1:],
            # Without a policy the vendor has no account, which holds the invoice.
            vendor_type=policy.vendor_type if policy else VendorType.COMPANY,
            requires_po=policy.requires_po if policy else True,
            default_account=policy.default_account if policy else None,
        )

    def bills(self, vendor_id: str) -> list[PostedBill]:
        rows = self._read(
            "account.move",
            [
                ["move_type", "=", "in_invoice"],
                ["partner_id", "=", int(vendor_id)],
                ["state", "!=", "cancel"],
            ],
            ["ref", "invoice_date", "amount_total", "invoice_origin"],
        )
        return [
            PostedBill(
                id=str(row["id"]),
                vendor_id=vendor_id,
                invoice_number=row["ref"] or "",
                issue_date=date.fromisoformat(row["invoice_date"]) if row["invoice_date"] else None,
                total=to_money(row["amount_total"]),
                origin=row["invoice_origin"] or None,
            )
            for row in rows
        ]

    def purchase_order(self, reference: str) -> PurchaseOrder | None:
        orders = self._read(
            "purchase.order",
            [["name", "=", reference.strip().upper()], ["state", "in", ["purchase", "done"]]],
            ["name", "partner_id"],
        )
        if not orders:
            return None
        lines = self._read(
            "purchase.order.line",
            [["order_id", "=", orders[0]["id"]], ["display_type", "=", False]],
            ["name", "product_qty", "price_unit", "discount", "qty_received", "qty_invoiced"],
        )
        return PurchaseOrder(
            reference=orders[0]["name"],
            vendor_id=str(orders[0]["partner_id"][0]),
            lines=[
                PurchaseOrderLine(
                    id=str(line["id"]),
                    description=line["name"],
                    quantity=Decimal(str(line["product_qty"])),
                    unit_price=Decimal(str(line["price_unit"]))
                    * (1 - Decimal(str(line["discount"])) / 100),
                    received=Decimal(str(line["qty_received"])),
                    billed=Decimal(str(line["qty_invoiced"])),
                )
                for line in lines
            ],
        )

    # Writing

    def create_draft_bill(self, draft: BillDraft) -> str:
        """Odoo adds the bill up on its own; if it disagrees, the draft is removed."""
        values = {
            "move_type": "in_invoice",
            "partner_id": int(draft.vendor_id),
            "ref": draft.invoice_number,
            "invoice_date": draft.issue_date.isoformat(),
            "invoice_origin": draft.origin,
            "invoice_line_ids": [[0, 0, self._line(draft, line)] for line in draft.lines],
        }
        if draft.due_date is not None:
            values["invoice_date_due"] = draft.due_date.isoformat()
        [bill_id] = self.call("account.move", "create", vals_list=[values])
        total = self._total(bill_id)
        if total != draft.total and abs(total - draft.total) <= CENT * len(draft.lines):
            self._copy_printed_vat(bill_id, draft)
            total = self._total(bill_id)
        if total != draft.total:
            self.call("account.move", "unlink", ids=[bill_id])
            raise ErpTotalMismatch(draft.total, total)
        return str(bill_id)

    def _total(self, bill_id: int) -> Decimal:
        [bill] = self.call("account.move", "read", ids=[bill_id], fields=["amount_total"])
        return to_money(bill["amount_total"])

    def _copy_printed_vat(self, bill_id: int, draft: BillDraft) -> None:
        """Settle cents: a vendor may round VAT per line while Odoo rounds the whole bill.

        The printed amounts already passed the arithmetic checks, which accept both ways.
        """
        names = {
            f"{line.vat_rate.normalize():f}": self._vat_name(draft, line) for line in draft.lines
        }
        printed = {
            self._tax(names[rate]): float(tax.amount)
            for tax in draft.tax_breakdown
            if tax.amount and (rate := f"{tax.rate.normalize():f}") in names
        }
        rows = self._read(
            "account.move.line",
            [["move_id", "=", bill_id], ["display_type", "=", "tax"]],
            ["tax_line_id"],
        )
        changes = [
            [1, row["id"], {"amount_currency": printed[row["tax_line_id"][0]]}]
            for row in rows
            if row["tax_line_id"] and row["tax_line_id"][0] in printed
        ]
        self.call("account.move", "write", ids=[bill_id], vals={"line_ids": changes})

    def _line(self, draft: BillDraft, line: BillLine) -> dict[str, Any]:
        quantity, price, discount = line.quantity, line.unit_price, line.discount_pct
        name = line.description
        # Odoo keeps two decimals of price and quantity. When that loses money (electricity,
        # telephony), register one unit at the line's total and keep the detail in the text.
        kept = to_money(price) * to_money(quantity) * (1 - discount / 100)
        if to_money(kept) != line.line_total and line.po_line_id is None:
            name = f"{name} ({quantity} × {price})"
            quantity, price, discount = Decimal(1), line.line_total, Decimal(0)
        values: dict[str, Any] = {
            "name": name,
            "quantity": float(quantity),
            "price_unit": float(price),
            "discount": float(discount),
            "account_id": self._account(line.account_code),
            "tax_ids": [[6, 0, self._line_taxes(draft, line)]],
        }
        if line.po_line_id is not None:
            values["purchase_line_id"] = int(line.po_line_id)
        return values

    def _vat_name(self, draft: BillDraft, line: BillLine) -> str:
        goods = line.account_code.startswith("60")
        rate = f"{line.vat_rate.normalize():f}"
        if line.vat_rate:
            return f"iva{rate}_{'bc' if goods else 'sc'}"
        if not draft.reverse_charge:
            return "iva0_bc"
        if draft.vendor_type is VendorType.EU_COMPANY:
            return f"iva{_REVERSE_CHARGE_RATE}_{'ic_bc' if goods else 'sp_in'}"
        return f"iva{_REVERSE_CHARGE_RATE}_isp"

    def _line_taxes(self, draft: BillDraft, line: BillLine) -> list[int]:
        names = [self._vat_name(draft, line)]
        if draft.withholding_rate:
            rent = "a" if draft.vendor_type is VendorType.LANDLORD else ""
            names.append(f"irpf{draft.withholding_rate.normalize():f}{rent}")
        return [self._tax(name) for name in names]

    def _tax(self, name: str) -> int:
        if name not in self._taxes:
            rows = self._read(
                "ir.model.data",
                [["model", "=", "account.tax"], ["name", "=like", f"%\\_{_TAX}{name}"]],
                ["res_id"],
            )
            if len(rows) != 1:
                raise ErpRejected(f"Odoo has no purchase tax {name!r}")
            self._taxes[name] = rows[0]["res_id"]
        return self._taxes[name]

    def _account(self, code: str) -> int:
        if code not in self._accounts:
            rows = self._read("account.account", [["code", "=like", f"{code}%"]], ["code"])
            if not rows:
                raise ErpRejected(f"Odoo has no account {code}")
            self._accounts[code] = min(rows, key=lambda row: str(row["code"]))["id"]
        return self._accounts[code]
