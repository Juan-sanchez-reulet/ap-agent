"""The whole path with a scripted reader and an in-memory ERP, attacks included."""

import threading
from collections.abc import Callable
from decimal import Decimal
from pathlib import Path
from typing import Any

import pytest
from langgraph.checkpoint.memory import InMemorySaver

from apagent.domain import BillDraft, Invoice
from apagent.erp import ErpError, ErpTotalMismatch, FakeErp
from apagent.extraction.extractor import ExtractionResult
from apagent.flow import Action, Decision, InvoiceFlow, LocalLock, ReviewError, Status
from tests.builders import TODAY, invoice, line, stationery, world


class ScriptedExtractor:
    """Returns the invoice registered for each file."""

    def __init__(self) -> None:
        self.answers: dict[bytes, Invoice | str | Exception] = {}
        self.calls = 0

    def extract_from_pdf(self, data: bytes) -> ExtractionResult:
        self.calls += 1
        answer = self.answers[data]
        if isinstance(answer, Exception):
            raise answer
        if isinstance(answer, str):
            return ExtractionResult(None, None, answer, 2, False, 0.0)
        return ExtractionResult(answer, None, None, 1, False, 0.0)


class Office:
    def __init__(self, tmp_path: Path, erp: FakeErp | None = None) -> None:
        self.erp = erp or FakeErp(world())
        self.reader = ScriptedExtractor()
        self.saver = InMemorySaver()
        self.lock = LocalLock()
        self.documents = tmp_path / "documents"
        self.flow = self.restart()

    def restart(self) -> InvoiceFlow:
        """A new process: only the checkpoints, the documents and the ERP survive."""
        self.flow = InvoiceFlow(
            self.reader, self.erp, self.saver, self.lock, self.documents, today=lambda: TODAY
        )
        return self.flow

    def receive(self, name: str, answer: Invoice | str | Exception) -> Any:
        self.reader.answers[name.encode()] = answer
        return self.flow.submit(name.encode())


@pytest.fixture
def office(tmp_path: Path) -> Office:
    return Office(tmp_path)


def decide(case: Any, action: Action, **extra: Any) -> Decision:
    values = {"reviewer": "Ana", "token": case.token, "reason": "checked by phone"}
    return Decision(action=action, **{**values, **extra})


def events(case: Any) -> list[str]:
    return [entry["event"] for entry in case.audit]


def test_clean_invoice_becomes_one_draft(office: Office) -> None:
    case = office.receive("a.pdf", invoice())
    assert (case.status, case.bill_id) == (Status.DRAFTED, "FAKE-1")
    assert events(case) == ["extracted", "checked", "drafted"]
    assert office.erp.drafts[0].total == Decimal("457.38")


def test_same_file_twice_is_one_case(office: Office) -> None:
    first = office.receive("a.pdf", invoice())
    assert office.flow.submit(b"a.pdf") == first
    assert office.reader.calls == 1 and len(office.erp.drafts) == 1


def test_same_invoice_in_another_file_is_held(office: Office) -> None:
    office.receive("a.pdf", stationery())
    rescan = office.receive("b.pdf", stationery(invoice_number="PC 2026/0500"))
    assert rescan.status is Status.NEEDS_REVIEW
    assert [issue.code for issue in rescan.issues] == ["DUPLICATE_INVOICE"]
    assert len(office.erp.drafts) == 1


def test_a_blocker_cannot_be_approved(office: Office) -> None:
    case = office.receive("a.pdf", stationery(issuer_iban="ES6000491500051234567892"))
    assert [issue.code for issue in case.issues] == ["IBAN_CHANGED"]
    with pytest.raises(ReviewError, match="blocker"):
        office.flow.decide(case.id, decide(case, Action.APPROVE))
    assert office.erp.drafts == []


def test_the_graph_itself_refuses_a_forged_approval(office: Office) -> None:
    """Even if a caller skips the service and resumes the graph directly."""
    case = office.receive("a.pdf", stationery(issuer_iban="ES6000491500051234567892"))
    office.flow._run(case.id, _resume(decide(case, Action.APPROVE).model_dump(mode="json")))
    after = office.flow.get(case.id)
    assert after.status is Status.NEEDS_REVIEW and events(after)[-1] == "refused"
    assert office.erp.drafts == []


def _resume(value: Any) -> Any:
    from langgraph.types import Command

    return Command(resume=value)


def test_large_amounts_need_a_person(office: Office) -> None:
    case = office.receive("a.pdf", _large())
    assert case.status is Status.NEEDS_REVIEW and case.issues == []
    assert case.review_reasons == ["AMOUNT_OVER_LIMIT"]
    done = office.flow.decide(case.id, decide(case, Action.APPROVE))
    assert done.status is Status.DRAFTED
    assert done.audit[-2]["reviewer"] == "Ana"


def _large() -> Invoice:
    return invoice(
        line("Papel A4", "300", "4.50"),
        issuer_tax_id="B46871232",
        issuer_iban="ES9121000418450200051332",
        po_reference=None,
        invoice_number="PC-2026-0501",
    )


def test_an_approval_cannot_be_replayed(office: Office) -> None:
    case = office.receive("a.pdf", _large())
    approval = decide(case, Action.APPROVE)
    office.flow.decide(case.id, approval)
    with pytest.raises(ReviewError, match="drafted"):
        office.flow.decide(case.id, approval)
    assert len(office.erp.drafts) == 1


def test_an_approval_does_not_cover_a_later_version(office: Office) -> None:
    case = office.receive("a.pdf", _large())
    edited = _large().model_copy(update={"invoice_number": "PC-2026-0777"})
    office.flow.decide(case.id, decide(case, Action.EDIT, invoice=edited))
    with pytest.raises(ReviewError, match="changed"):
        office.flow.decide(case.id, decide(case, Action.APPROVE))


def test_the_erp_changed_between_review_and_approval(office: Office) -> None:
    case = office.receive("a.pdf", _large())
    office.erp.world.vendors[0].iban = "ES6000491500051234567892"
    after = office.flow.decide(case.id, decide(case, Action.APPROVE))
    assert after.status is Status.NEEDS_REVIEW
    assert [issue.code for issue in after.issues] == ["IBAN_CHANGED"]
    assert office.erp.drafts == []


def test_an_edit_goes_through_the_controls_again(office: Office) -> None:
    case = office.receive("a.pdf", stationery(invoice_number=None))
    still_wrong = stationery(total=Decimal("1.00"))
    case = office.flow.decide(case.id, decide(case, Action.EDIT, invoice=still_wrong))
    assert case.status is Status.NEEDS_REVIEW
    case = office.flow.decide(case.id, decide(case, Action.EDIT, invoice=stationery()))
    assert case.status is Status.DRAFTED
    assert [e["before"]["invoice_number"] for e in case.audit if e["event"] == "edited"] == [
        None,
        "PC-2026-0500",
    ]


def test_recheck_after_the_erp_was_corrected(office: Office) -> None:
    new_iban = "ES6000491500051234567892"
    case = office.receive("a.pdf", stationery(issuer_iban=new_iban))
    office.erp.world.vendors[0].iban = new_iban
    assert office.flow.decide(case.id, decide(case, Action.RECHECK)).status is Status.DRAFTED


def test_rejected_invoices_stay_out(office: Office) -> None:
    case = office.receive("a.pdf", stationery(total=Decimal("1.00")))
    assert office.flow.decide(case.id, decide(case, Action.REJECT)).status is Status.REJECTED
    assert office.flow.submit(b"a.pdf").status is Status.REJECTED
    assert office.erp.drafts == []


def test_an_unreadable_invoice_waits_and_can_be_typed_in(office: Office) -> None:
    case = office.receive("scan.pdf", "NO_TEXT_LAYER")
    assert [issue.code for issue in case.issues] == ["EXTRACTION_FAILED"]
    again = office.flow.decide(case.id, decide(case, Action.RECHECK))
    assert [issue.code for issue in again.issues] == ["EXTRACTION_FAILED"]
    done = office.flow.decide(again.id, decide(again, Action.EDIT, invoice=stationery()))
    assert done.status is Status.DRAFTED


def test_a_model_outage_stops_the_case_and_resume_continues_it(office: Office) -> None:
    with pytest.raises(ConnectionError):
        office.receive("a.pdf", ConnectionError("model down"))
    [case] = office.flow.cases()
    assert case.status is Status.STOPPED
    office.reader.answers[b"a.pdf"] = stationery()
    assert office.restart().resume(case.id).status is Status.DRAFTED


class FlakyErp(FakeErp):
    """Fails around the write, which is where a duplicate could be born."""

    fail: Callable[[], None] | None = None
    before_write: Exception | None = None
    after_write: BaseException | None = None

    def create_draft_bill(self, draft: BillDraft) -> str:
        if self.before_write:
            error, self.before_write = self.before_write, None
            raise error
        bill_id = super().create_draft_bill(draft)
        if self.after_write:
            crash, self.after_write = self.after_write, None
            raise crash
        return bill_id


@pytest.mark.parametrize("crash", [ErpError("timeout"), KeyboardInterrupt()])
def test_a_crash_after_the_write_does_not_create_a_second_draft(
    tmp_path: Path, crash: BaseException
) -> None:
    erp = FlakyErp(world())
    office = Office(tmp_path, erp)
    erp.after_write = crash
    with pytest.raises(type(crash)):
        office.receive("a.pdf", stationery())
    [case] = office.restart().cases()
    assert case.status is Status.STOPPED and len(erp.drafts) == 1
    done = office.flow.resume(case.id)
    assert (done.status, done.bill_id) == (Status.DRAFTED, "FAKE-1")
    assert len(erp.drafts) == 1 and events(done)[-1] == "draft_found"


def test_a_failure_before_the_write_is_retried(tmp_path: Path) -> None:
    erp = FlakyErp(world())
    office = Office(tmp_path, erp)
    erp.before_write = ErpError("down")
    with pytest.raises(ErpError):
        office.receive("a.pdf", stationery())
    [case] = office.restart().cases()
    assert office.flow.resume(case.id).status is Status.DRAFTED
    assert len(erp.drafts) == 1


def test_a_total_the_erp_does_not_agree_with_is_held(tmp_path: Path) -> None:
    erp = FlakyErp(world())
    office = Office(tmp_path, erp)
    erp.before_write = ErpTotalMismatch(Decimal("54.45"), Decimal("54.46"))
    case = office.receive("a.pdf", stationery())
    assert case.status is Status.NEEDS_REVIEW
    assert [issue.code for issue in case.issues] == ["ERP_TOTAL_MISMATCH"]


def test_two_files_of_one_invoice_at_the_same_time(tmp_path: Path) -> None:
    barrier = threading.Barrier(2)

    class SlowErp(FakeErp):
        def create_draft_bill(self, draft: BillDraft) -> str:
            threading.Event().wait(0.05)
            return super().create_draft_bill(draft)

    office = Office(tmp_path, SlowErp(world()))
    for name in (b"a.pdf", b"b.pdf"):
        office.reader.answers[name] = stationery()

    def send(name: bytes) -> None:
        barrier.wait()
        office.flow.submit(name)

    workers = [threading.Thread(target=send, args=(name,)) for name in (b"a.pdf", b"b.pdf")]
    for worker in workers:
        worker.start()
    for worker in workers:
        worker.join()
    assert len(office.erp.drafts) == 1
    assert sorted(case.status for case in office.flow.cases()) == ["drafted", "needs_review"]


def test_case_ids_cannot_escape_the_documents_folder(office: Office) -> None:
    with pytest.raises(KeyError):
        office.flow.get("../../etc/passwd")


def test_a_decision_must_be_complete() -> None:
    with pytest.raises(ValueError, match="reason"):
        Decision(action=Action.REJECT, reviewer="Ana", token="t")
    with pytest.raises(ValueError, match="name"):
        Decision(action=Action.APPROVE, reviewer=" ", token="t")
    with pytest.raises(ValueError, match="edit"):
        Decision(action=Action.EDIT, reviewer="Ana", token="t", reason="x")
