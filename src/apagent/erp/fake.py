from collections import defaultdict
from decimal import Decimal
from pathlib import Path

from pydantic import TypeAdapter

from apagent.domain import BillDraft, Company, PostedBill, PurchaseOrder, Vendor
from apagent.world import World

_DRAFTS = TypeAdapter(list[BillDraft])


class FakeErp:
    """In-memory ERP loaded from `world.json`, for tests, evals and local demos.

    With `store`, the drafts it creates survive between runs.
    """

    def __init__(self, world: World, store: Path | None = None) -> None:
        self.world = world
        self.store = store
        self.drafts: list[BillDraft] = []
        if store is not None and store.exists():
            self.drafts = _DRAFTS.validate_json(store.read_bytes())

    def company(self) -> Company:
        return self.world.company

    def vendor_by_tax_id(self, tax_id: str) -> Vendor | None:
        return self.world.validation_context().vendor_by_tax_id(tax_id)

    def bills(self, vendor_id: str) -> list[PostedBill]:
        created = [
            PostedBill(
                id=f"FAKE-{number}",
                vendor_id=draft.vendor_id,
                invoice_number=draft.invoice_number,
                issue_date=draft.issue_date,
                total=draft.total,
                origin=draft.origin,
            )
            for number, draft in enumerate(self.drafts, start=1)
        ]
        return [b for b in [*self.world.bills, *created] if b.vendor_id == vendor_id]

    def purchase_order(self, reference: str) -> PurchaseOrder | None:
        wanted = reference.strip().upper()
        found = next((o for o in self.world.purchase_orders if o.reference == wanted), None)
        if found is None:
            return None
        billed: defaultdict[str | None, Decimal] = defaultdict(Decimal)
        for draft in self.drafts:
            for line in draft.lines:
                billed[line.po_line_id] += line.quantity
        lines = [
            line.model_copy(update={"billed": line.billed + billed[line.id]})
            for line in found.lines
        ]
        return found.model_copy(update={"lines": lines})

    def create_draft_bill(self, draft: BillDraft) -> str:
        self.drafts.append(draft)
        if self.store is not None:
            self.store.parent.mkdir(parents=True, exist_ok=True)
            self.store.write_bytes(_DRAFTS.dump_json(self.drafts, indent=2))
        return f"FAKE-{len(self.drafts)}"
