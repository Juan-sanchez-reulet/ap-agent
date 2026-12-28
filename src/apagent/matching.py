"""Invoice ↔ purchase order ↔ goods received. Deterministic, offline."""

import re
import unicodedata
from collections import defaultdict
from dataclasses import dataclass, field
from decimal import Decimal

from apagent.domain import (
    Invoice,
    Issue,
    LineItem,
    PurchaseOrder,
    PurchaseOrderLine,
    Severity,
    Vendor,
)
from apagent.validation import codes

PRICE_TOLERANCE = Decimal("0.02")
MIN_SIMILARITY = 0.5


@dataclass(frozen=True)
class MatchResult:
    issues: list[Issue] = field(default_factory=list)
    po_line_ids: dict[int, str] = field(default_factory=dict)  # invoice line index -> PO line


def _blocker(code: str, message: str, where: str, **evidence: object) -> Issue:
    return Issue(
        code=code,
        severity=Severity.BLOCKER,
        field=where,
        message=message,
        evidence={key: str(value) for key, value in evidence.items()},
    )


def _words(text: str) -> set[str]:
    plain = unicodedata.normalize("NFKD", text).encode("ascii", "ignore").decode().lower()
    return set(re.findall(r"[a-z0-9]+", plain))


def _similarity(a: str, b: str) -> float:
    left, right = _words(a), _words(b)
    return len(left & right) / min(len(left), len(right)) if left and right else 0.0


def _find_line(line: LineItem, order: PurchaseOrder) -> PurchaseOrderLine | None:
    """The best match by description, or None when there is none or two fit equally well."""
    scored = sorted(
        ((_similarity(line.description, po.description), po) for po in order.lines),
        key=lambda pair: pair[0],
        reverse=True,
    )
    if not scored or scored[0][0] < MIN_SIMILARITY:
        return None
    if len(scored) > 1 and scored[1][0] == scored[0][0]:
        return None
    return scored[0][1]


def match_purchase_order(
    invoice: Invoice, vendor: Vendor, order: PurchaseOrder | None
) -> MatchResult:
    """Check the invoice against the order it cites.

    `order` is whatever the ERP holds under `invoice.po_reference`, or None.
    """
    if invoice.po_reference is None:
        if not vendor.requires_po:
            return MatchResult()
        message = f"{vendor.name} only invoices against a purchase order and none is cited"
        return MatchResult([_blocker(codes.PO_MISSING, message, "po_reference")])
    if order is None or order.vendor_id != vendor.id:
        message = f"Purchase order {invoice.po_reference} does not exist for {vendor.name}"
        return MatchResult([_blocker(codes.PO_NOT_FOUND, message, "po_reference")])

    issues: list[Issue] = []
    matched: dict[int, str] = {}
    invoiced: defaultdict[str, Decimal] = defaultdict(Decimal)
    for index, line in enumerate(invoice.lines):
        where = f"lines[{index}]"
        po_line = _find_line(line, order)
        if po_line is None:
            message = f"{line.description!r} matches no single line of order {order.reference}"
            issues.append(_blocker(codes.NOT_ORDERED, message, where))
            continue
        matched[index] = po_line.id
        invoiced[po_line.id] += line.quantity
        if line.quantity == 0:
            continue
        price = line.line_total / line.quantity  # what is really charged, after discounts
        if price > po_line.unit_price * (1 + PRICE_TOLERANCE):
            issues.append(
                _blocker(
                    codes.PRICE_MISMATCH,
                    f"{line.description!r} costs {price:.2f}, ordered at {po_line.unit_price}",
                    where,
                    invoiced=f"{price:.4f}",
                    ordered=po_line.unit_price,
                )
            )
    for po_line in order.lines:
        available = po_line.received - po_line.billed
        if invoiced[po_line.id] > available:
            issues.append(
                _blocker(
                    codes.QTY_EXCEEDS_RECEIPT,
                    f"{po_line.description!r}: {invoiced[po_line.id]} invoiced, "
                    f"{available} received and not billed yet",
                    "lines",
                    invoiced=invoiced[po_line.id],
                    received=po_line.received,
                    billed=po_line.billed,
                )
            )
    return MatchResult(issues, matched)
