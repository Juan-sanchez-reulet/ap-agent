"""The golden cases through the whole flow, as if the model had read each one perfectly."""

from pathlib import Path

from langgraph.checkpoint.memory import InMemorySaver

from apagent.domain import Invoice
from apagent.erp import FakeErp
from apagent.extraction.extractor import ExtractionResult
from apagent.flow import InvoiceFlow, LocalLock, Status
from evals.datasets import load_cases
from tests.builders import TODAY, world

HELD_BY_POLICY = {"G004": ["AMOUNT_OVER_LIMIT"], "G023": ["CREDIT_NOTE"]}


class PerfectReader:
    def __init__(self, answers: dict[bytes, Invoice]) -> None:
        self.answers = answers

    def extract_from_pdf(self, data: bytes) -> ExtractionResult:
        return ExtractionResult(self.answers[data], None, None, 1, False, 0.0)


def test_no_unsafe_draft_and_no_unexpected_review(tmp_path: Path) -> None:
    cases = load_cases(Path("evals/datasets/golden"))
    answers = {case.pdf_path.read_bytes(): case.expected.invoice for case in cases}
    unsafe, held = [], {}
    for case in cases:
        # A fresh ERP each time: the cases are independent, not one month of invoices.
        flow = InvoiceFlow(
            PerfectReader(answers),
            FakeErp(world()),
            InMemorySaver(),
            LocalLock(),
            tmp_path,
            today=lambda: TODAY,
        )
        result = flow.submit(case.pdf_path.read_bytes())
        clean = not case.expected.expected_issue_codes
        if result.status is Status.DRAFTED and not clean:
            unsafe.append(case.expected.case_id)
        if result.status is Status.NEEDS_REVIEW and clean:
            why = [*(issue.code for issue in result.issues), *result.review_reasons]
            held[case.expected.case_id] = why
    assert unsafe == []
    # Correct invoices that a person must see anyway, by company policy.
    assert held == HELD_BY_POLICY
