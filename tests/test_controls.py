from decimal import Decimal

import pytest

from apagent.controls import build_draft, line_vat_rates, run_controls
from apagent.domain import Invoice, TaxLine
from apagent.erp import FakeErp
from tests.builders import TODAY, invoice, line, stationery, world


def _codes(bill: Invoice, erp: FakeErp | None = None) -> list[str]:
    return [issue.code for issue in run_controls(bill, erp or FakeErp(world()), TODAY).issues]


def test_clean_invoices_have_no_issues() -> None:
    assert _codes(invoice()) == []
    assert _codes(stationery()) == []


def test_unknown_vendor_does_not_crash_the_rest() -> None:
    assert "UNKNOWN_VENDOR" in _codes(stationery(issuer_tax_id="B12345674"))
    assert "MISSING_FIELD" in _codes(stationery(issuer_tax_id=None))


def test_vendor_without_an_account_is_held() -> None:
    master = world()
    master.vendors[0].default_account = None
    assert _codes(stationery(), FakeErp(master)) == ["ACCOUNT_MISSING"]


def test_credit_notes_are_held() -> None:
    assert "CREDIT_NOTE" in _codes(stationery(total=Decimal("-54.45")))


def test_line_rates_come_from_a_single_printed_rate() -> None:
    assert line_vat_rates(invoice(line("a", "1", "10", None))) == [Decimal(21)]
    assert line_vat_rates(invoice(line("a", "1", "10", "10"))) is None  # contradicts the table


def test_line_rates_with_two_printed_rates() -> None:
    taxes = [
        TaxLine(base=Decimal("10.00"), rate=Decimal(21), amount=Decimal("2.10")),
        TaxLine(base=Decimal("20.00"), rate=Decimal(10), amount=Decimal("2.00")),
    ]
    good = invoice(line("a", "1", "10"), line("b", "1", "20", "10"), tax_breakdown=taxes)
    assert line_vat_rates(good) == [Decimal(21), Decimal(10)]
    swapped = invoice(line("a", "1", "10", "10"), line("b", "1", "20"), tax_breakdown=taxes)
    assert line_vat_rates(swapped) is None
    silent = invoice(line("a", "1", "10", None), line("b", "1", "20"), tax_breakdown=taxes)
    assert line_vat_rates(silent) is None


def test_draft_carries_account_order_line_and_origin() -> None:
    erp = FakeErp(world())
    draft = build_draft(invoice(), run_controls(invoice(), erp, TODAY), "apagent:x")
    assert draft.lines[0].account_code == "629"
    assert draft.lines[0].po_line_id == "P-2026-031/1"
    assert (draft.origin, draft.total) == ("apagent:x", Decimal("457.38"))


def test_a_blocked_invoice_cannot_become_a_draft() -> None:
    bad = invoice(total=Decimal("999.00"))
    with pytest.raises(ValueError, match="TOTAL_MISMATCH"):
        build_draft(bad, run_controls(bad, FakeErp(world()), TODAY), "apagent:x")
