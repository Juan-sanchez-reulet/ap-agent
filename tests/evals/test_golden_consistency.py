from pathlib import Path

import pytest

from apagent.validation import codes, validate_invoice
from apagent.world import load_world
from evals.datasets import EvalCase, load_cases

GOLDEN_DIR = Path("evals/datasets/golden")
CASES = load_cases(GOLDEN_DIR) if GOLDEN_DIR.exists() else []


@pytest.mark.skipif(not CASES, reason="no golden cases yet")
@pytest.mark.parametrize("case", CASES, ids=lambda c: c.expected.case_id)
def test_expected_issues_match_validators(case: EvalCase) -> None:
    context = load_world(Path("evals/world.json")).validation_context()
    codes = {issue.code for issue in validate_invoice(case.expected.invoice, context)}
    assert codes == set(case.expected.expected_issue_codes)


@pytest.mark.skipif(not CASES, reason="no golden cases yet")
@pytest.mark.parametrize("case", CASES, ids=lambda c: c.expected.case_id)
def test_pdf_exists(case: EvalCase) -> None:
    assert case.pdf_path.is_file(), f"missing {case.pdf_path}"


def test_every_issue_code_has_a_golden_case() -> None:
    all_codes = {value for name, value in vars(codes).items() if name.isupper()}
    covered = {code for case in CASES for code in case.expected.expected_issue_codes}
    without_case = {"SUBTOTAL_MISMATCH", "IRPF_AMOUNT_MISMATCH", "INVALID_IBAN"}
    without_case |= {"VAT_EXEMPTION_UNJUSTIFIED"}  # covered by unit tests only, for now
    # Raised by the flow, not by the validators the golden set is scored on.
    without_case |= {"PO_MISSING", "PO_NOT_FOUND", "NOT_ORDERED", "PRICE_MISMATCH"}
    without_case |= {"QTY_EXCEEDS_RECEIPT", "ACCOUNT_MISSING", "LINE_VAT_UNKNOWN"}
    without_case |= {"CREDIT_NOTE", "EXTRACTION_FAILED", "ERP_REJECTED", "ERP_TOTAL_MISMATCH"}
    assert all_codes - covered == without_case


def test_case_id_must_match_folder(tmp_path: Path) -> None:
    folder = tmp_path / "G999"
    folder.mkdir()
    (folder / "expected.json").write_text(
        '{"case_id": "G001", "description": "x", "source": "manual_template", '
        '"invoice": {}, "expected_issue_codes": []}',
        encoding="utf-8",
    )
    with pytest.raises(ValueError, match="G999"):
        load_cases(tmp_path)
